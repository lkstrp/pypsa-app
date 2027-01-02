"""The reconcile job does every network file write: each due kind on its own."""

from __future__ import annotations

import contextlib
import hashlib
import os
import pickle
import shutil
import threading
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import h5py
import netCDF4
import numpy as np
import psutil
import pytest
from sqlalchemy import select

from pypsa_app.backend.errors import (
    NetworkConvertingError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import (
    Job,
    NetworkSourceVerdict,
    Project,
    ProjectRole,
    RunStatus,
    SourceOrigin,
    StudyRun,
    User,
    VerdictKind,
)
from pypsa_app.backend.services.access.policy import Access
from pypsa_app.backend.services.networks import ingest
from pypsa_app.backend.services.networks import reconcile as reconcile_module
from pypsa_app.backend.services.networks import scan as scan_module
from pypsa_app.backend.services.networks.reconcile import (
    INTERRUPTED_DETAIL,
    MAX_CONVERSION_ATTEMPTS,
    reconcile,
)
from pypsa_app.backend.services.networks.records import open_network
from pypsa_app.backend.services.networks.scan import scan
from pypsa_app.backend.services.networks.verdicts import (
    read_verdicts,
    set_verdict,
    staged_key,
)
from pypsa_app.backend.services.projects.publish import fetch_into_tier
from pypsa_app.backend.workdir.networks import conversion_staging_root
from pypsa_app.backend.workdir.paths import project_dir, store_dir
from pypsa_app.backend.workdir.record import read_stamp
from pypsa_app.backend.workdir.tree import register_tier_fetcher
from pypsa_app.backend.workdir.uploads import (
    list_staged_uploads,
    partial_upload_path,
    stage_upload,
)
from pypsa_app.worker.jobs import reconcile as worker_reconcile
from pypsa_app.worker.jobs.reconcile import entry
from runner.plugin.pypsa_app_snapshot._walk import save_state, tier_object
from runner.sitetier import tier_root
from tests.support.agent_monitors import finish_writing
from tests.support.git import mark_checkout
from tests.support.linked_files import add_reference, write_marker
from tests.support.networks import (
    add_network,
    age_partial,
    age_verdict,
    check_by_study,
    clashing_network_file,
    convert_in_place,
    cutout_stub_nc,
    record_verdict,
    skip_unless_case_sensitive,
    stage_file,
    stamp_record,
    write_nc,
)
from tests.support.settings import settings_override
from tests.support.site_tier import stock
from tests.support.study import study_of, study_run
from tests.support.users import add_project
from tests.support.workdir import add_live_run

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session


@pytest.fixture
def env(db: Session, monkeypatch: pytest.MonkeyPatch):
    # Records here are written a moment before the scan looks at them.
    monkeypatch.setattr(scan_module, "ORPHAN_GRACE_SECONDS", 0.0)
    system = db.scalar(select(User).where(User.username == "system"))
    project = add_project(db, system)
    root = project_dir(project)
    mark_checkout(root)
    return db, project, root


def verdicts(db: Session, project: Project) -> dict[str, NetworkSourceVerdict]:
    db.expire_all()
    return read_verdicts(db, project)


def converting(
    monkeypatch: pytest.MonkeyPatch, during: Callable[[str], None] | None = None
) -> list[str]:
    """Log each conversion by source name, calling `during` while it runs."""
    real = reconcile_module.convert_to_record
    names: list[str] = []

    def convert(*args, **kwargs) -> None:
        names.append(kwargs["display_name"])
        if during is not None:
            during(kwargs["display_name"])
        real(*args, **kwargs)

    monkeypatch.setattr(reconcile_module, "convert_to_record", convert)
    return names


def raising(monkeypatch: pytest.MonkeyPatch, exc: BaseException) -> list[str]:
    def fail(_name: str) -> None:
        raise exc

    return converting(monkeypatch, fail)


def test_an_unsniffed_cutout_gets_a_not_network_verdict(env) -> None:
    db, project, root = env
    cutout_stub_nc(root / "cutouts" / "europe.nc")

    reconcile(project)

    verdict = verdicts(db, project)["cutouts/europe.nc"]
    assert verdict.kind is VerdictKind.NOT_NETWORK
    assert scan(db, project, live=False).entries == []


def test_a_cutout_does_not_reserve_the_record_path(env) -> None:
    db, project, root = env
    check_by_study(db, project, "foo.NC", "foo.nc")
    skip_unless_case_sensitive(root)
    cutout_stub_nc(root / "foo.NC")
    write_nc(root / "foo.nc")

    reconcile(project)

    assert read_stamp(root / "foo.record").source_path == "foo.nc"
    assert [e.path for e in scan(db, project, live=False).entries] == ["foo.record"]


def test_a_network_with_data_in_another_file_fails_with_the_reason(
    env, tmp_path: Path
) -> None:
    db, project, root = env
    check_by_study(db, project, "study.nc")
    write_nc(root / "study.nc")
    with h5py.File(root / "study.nc", "r+") as f:
        add_reference(f, "link", write_marker(tmp_path / "outside"))

    reconcile(project)

    (listed,) = scan(db, project, live=False).entries
    assert listed.state == "failed"
    assert "an external link" in listed.error


def test_an_unprocessable_source_fails_for_good(env) -> None:
    db, project, root = env
    check_by_study(db, project, "study.nc")
    write_nc(root / "study.nc")
    source = root / "study.nc"

    def refuse(*_args, **_kwargs):
        msg = "voltage has two dtypes"
        raise UnprocessableError(msg)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(reconcile_module, "convert_to_record", refuse)
        reconcile(project)

    verdict = verdicts(db, project)["study.nc"]
    assert (verdict.kind, verdict.transient) == (VerdictKind.FAILED, False)
    assert verdict.detail == "voltage has two dtypes"
    assert verdict.retry_at is None
    assert not (root / "study.record").exists()
    listed = scan(db, project, live=False)
    assert [(e.state, e.error) for e in listed.entries] == [
        ("failed", "voltage has two dtypes")
    ]
    assert listed.due_sources == []
    assert source.exists()


def test_a_file_too_large_to_convert_is_tried_again_only_once_it_changes(
    env,
) -> None:
    db, project, root = env
    check_by_study(db, project, "a.nc", "b.nc")
    write_nc(root / "a.nc")
    settings_override(networks={"conversion_memory_mb": 50})

    reconcile(project)

    failed = verdicts(db, project)["a.nc"]
    assert (failed.transient, failed.attempts, failed.retry_at) == (False, 1, None)
    assert failed.detail == (
        "a.nc needs more than the 0.0488 GB of memory a conversion may use. "
        "The file is too large, not damaged."
    )

    settings_override(networks={"conversion_memory_mb": None})
    write_nc(root / "b.nc")
    reconcile(project)

    # With room for it now, a second try would have converted `a.nc`.
    assert read_stamp(root / "b.record").source_path == "b.nc"
    assert not (root / "a.record").exists()
    assert verdicts(db, project)["a.nc"].detail == failed.detail

    write_nc(root / "a.nc", name="changed")
    reconcile(project)

    assert read_stamp(root / "a.record").name == "changed"
    assert "a.nc" not in verdicts(db, project)


def _kill_first_conversion_child(stop: threading.Event, killed: list[int]) -> None:
    """Kill the first conversion child of this process as soon as it shows up."""
    while not stop.wait(0.01):
        for child in psutil.Process().children():
            # A child may end between being listed and being read.
            with contextlib.suppress(psutil.Error):
                if "pypsa_app.backend.workdir.conversion_child" in child.cmdline():
                    child.kill()
                    killed.append(child.pid)
                    return


def test_a_killed_conversion_fails_for_good_and_the_next_file_converts(env) -> None:
    db, project, root = env
    check_by_study(db, project, "a.nc", "b.nc")
    write_nc(root / "a.nc")
    write_nc(root / "b.nc")
    stop = threading.Event()
    killed: list[int] = []
    killer = threading.Thread(target=_kill_first_conversion_child, args=(stop, killed))
    killer.start()
    try:
        reconcile(project)
    finally:
        stop.set()
        killer.join()

    assert len(killed) == 1
    ((rel, verdict),) = verdicts(db, project).items()
    assert (verdict.transient, verdict.attempts, verdict.retry_at) == (False, 1, None)
    assert verdict.detail == (
        f"the conversion of {rel} stopped unexpectedly, the file may be damaged "
        "or need more memory than was free"
    )
    (converted,) = {"a.nc", "b.nc"} - {rel}
    assert [p.name for p in root.glob("*.record")] == [
        Path(converted).with_suffix(".record").name
    ]
    assert list(conversion_staging_root(project).iterdir()) == []


def test_a_disk_full_write_walks_the_ladder_and_sticks_failed(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project, root = env
    check_by_study(db, project, "study.nc")
    write_nc(root / "study.nc")
    raising(monkeypatch, UnavailableError("disk full"))

    for expected in (1, 2):
        reconcile(project, retry_delays=(0.0, 0.0))
        verdict = verdicts(db, project)["study.nc"]
        assert (verdict.transient, verdict.attempts) == (True, expected)
        assert verdict.detail == "disk full; it will be retried"
        assert verdict.retry_at is not None
    reconcile(project, retry_delays=(0.0, 0.0))

    verdict = verdicts(db, project)["study.nc"]
    assert not verdict.transient
    assert verdict.attempts == MAX_CONVERSION_ATTEMPTS
    assert verdict.retry_at is None
    assert verdict.detail == "disk full"
    listed = scan(db, project, live=False)
    assert [e.state for e in listed.entries] == ["failed"]
    assert listed.due_sources == []


def test_an_early_retry_waits_for_its_time(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project, root = env
    check_by_study(db, project, "study.nc")
    write_nc(root / "study.nc")
    calls = raising(monkeypatch, OSError("disk full"))

    reconcile(project)
    reconcile(project)

    assert len(calls) == 1
    verdict = verdicts(db, project)["study.nc"]
    assert verdict.detail == "the network file could not be read; it will be retried"
    waiting = scan(db, project, live=False)
    assert [e.state for e in waiting.entries] == ["converting"]
    assert waiting.due_sources == []
    monkeypatch.undo()
    age_verdict(db, project, "study.nc")
    monkeypatch.setattr(scan_module, "ORPHAN_GRACE_SECONDS", 0.0)
    reconcile(project)
    assert (root / "study.record").is_dir()
    assert "study.nc" not in verdicts(db, project)


def test_a_crash_mid_conversion_leaves_the_claimed_transient_row(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project, root = env
    check_by_study(db, project, "study.nc")
    write_nc(root / "study.nc")
    raising(monkeypatch, RuntimeError("boom"))

    reconcile(project)

    verdict = verdicts(db, project)["study.nc"]
    assert verdict.transient
    assert verdict.attempts == 1
    assert verdict.detail == f"{INTERRUPTED_DETAIL}; it will be retried"
    assert verdict.retry_at is not None


def test_a_claim_left_after_the_record_was_published_is_not_listed(env) -> None:
    db, project, root = env
    check_by_study(db, project, "study.nc")
    write_nc(root / "study.nc")
    reconcile(project)
    record_verdict(
        db,
        project,
        root,
        "study.nc",
        kind=VerdictKind.FAILED,
        detail=INTERRUPTED_DETAIL,
        origin=SourceOrigin.UPLOAD,
    )

    entries = scan(db, project, live=False).entries

    assert [(e.path, e.state) for e in entries] == [("study.record", "ready")]


def test_a_record_built_from_a_linked_source_survives_a_new_store_mtime(env) -> None:
    db, project, root = env
    check_by_study(db, project, "built.nc", "study.nc")
    built = write_nc(root.parent / "built.nc").read_bytes()
    tier = Path(tier_root(str(store_dir())))
    stock(tier, built)
    blob = tier_object(tier, hashlib.sha256(built).hexdigest())
    (root / "study.nc").symlink_to(blob)
    reconcile(project)

    # A blob evicted and fetched again need not come back with the same mtime.
    os.utime(blob, (1, 1))

    listing = scan(db, project, live=False)
    assert [(e.path, e.state) for e in listing.entries] == [("study.record", "ready")]
    assert not listing.due_sources


def test_a_result_still_in_the_store_is_converted_by_its_run(
    env, tmp_path: Path
) -> None:
    db, project, root = env
    check_by_study(db, project, "net.nc")
    run = add_live_run(db, project)
    data = write_nc(tmp_path / "net.nc").read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    tier = Path(tier_root(str(store_dir())))
    (root / "net.nc").symlink_to(tier_object(tier, digest))
    save_state(root, 1, {"net.nc": [1, len(data), 2 * 10**18, digest]})

    def fetch(_digest: str, _size: int | None) -> Path:
        blob = stock(tier, data)
        os.utime(blob, (1, 1))
        return blob

    register_tier_fetcher(fetch)
    try:
        reconcile(project, run=run)
    finally:
        register_tier_fetcher(fetch_into_tier)

    assert states(db, project) == {"net.record": "ready"}


def test_an_unopened_network_evicted_from_the_store_stays_available(
    env, tmp_path: Path
) -> None:
    db, project, root = env
    data = write_nc(tmp_path / "step.nc").read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    tier = Path(tier_root(str(store_dir())))
    (root / "step.nc").symlink_to(tier_object(tier, digest))
    save_state(root, 1, {"step.nc": [1, len(data), 2 * 10**18, digest]})

    def fetch(_digest: str, _size: int | None) -> Path:
        blob = stock(tier, data)
        os.utime(blob, (1, 1))
        return blob

    register_tier_fetcher(fetch)
    try:
        reconcile(project)
    finally:
        register_tier_fetcher(fetch_into_tier)
    tier_object(tier, digest).unlink()

    listing = scan(db, project, live=False)

    assert [(e.path, e.state) for e in listing.entries] == [
        ("step.record", "available")
    ]
    assert not listing.due


@pytest.mark.parametrize("uploaded", [True, False], ids=["upload", "plain-file"])
def test_a_record_survives_its_source_becoming_a_store_link(
    env, tmp_path: Path, *, uploaded: bool
) -> None:
    db, project, root = env
    check_by_study(db, project, "networks/study.nc")
    built = write_nc(tmp_path / "study.nc")
    source = root / "networks" / "study.nc"
    if uploaded:
        stage_file(project, built)
    else:
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(built.read_bytes())
    reconcile(project)
    content = source.read_bytes()

    # Publishing swaps the file for a link to the blob, here one stored earlier.
    tier = Path(tier_root(str(store_dir())))
    stock(tier, content)
    blob = tier_object(tier, hashlib.sha256(content).hexdigest())
    os.utime(blob, (1, 1))
    source.unlink()
    source.symlink_to(blob)

    listing = scan(db, project, live=False)
    assert [(e.path, e.state) for e in listing.entries] == [
        ("networks/study.record", "ready")
    ]
    assert not listing.due_sources


def test_an_orphan_past_grace_is_dropped_and_its_verdict_pruned(env) -> None:
    db, project, root = env
    rel = add_network(project, rel="networks/gone.record")
    assert scan(db, project, live=False).entries == []  # hidden before it is dropped
    db.add(
        NetworkSourceVerdict(
            project_id=project.id,
            path="stale/source.nc",
            size=1,
            mtime_ns=1,
            kind=VerdictKind.NOT_NETWORK,
        )
    )
    db.commit()

    reconcile(project)

    assert not (root / rel).exists()
    assert verdicts(db, project) == {}


@pytest.mark.parametrize(
    ("options", "dropped"),
    [
        pytest.param(lambda _run: {}, False, id="live-run-keeps-it"),
        pytest.param(lambda run: {"run": run}, True, id="under-the-run-drops-it"),
    ],
)
def test_an_orphan_next_to_a_live_run_is_dropped_only_when_the_pass_allows_it(
    env, options, *, dropped: bool
) -> None:
    db, project, root = env
    rel = add_network(project, rel="networks/gone.record")
    run = add_live_run(db, project, RunStatus.RUNNING)

    reconcile(project, **options(run))

    assert (root / rel).exists() is not dropped


@pytest.mark.parametrize("linked", [False, True], ids=["file", "unfetched-link"])
@pytest.mark.parametrize("suffix", [".xlsx", ".h5"])
def test_a_record_stays_while_its_no_longer_accepted_source_is_there(
    env, suffix: str, *, linked: bool
) -> None:
    db, project, root = env
    source = root / "results" / f"old{suffix}"
    stamp_record(
        project, "results/old.record", name="old", source_path=f"results/old{suffix}"
    )
    if linked:
        tier = Path(tier_root(str(store_dir())))
        source.symlink_to(tier_object(tier, "c" * 64))
    else:
        source.write_bytes(b"an earlier network")

    reconcile(project)

    listing = scan(db, project, live=False)
    assert [(e.path, e.state) for e in listing.entries] == [
        ("results/old.record", "ready")
    ]
    assert not listing.due

    source.unlink()
    reconcile(project)

    assert not (root / "results" / "old.record").exists()
    assert scan(db, project, live=False).entries == []


def test_an_nc_file_replaces_the_record_made_from_an_excel_file(env) -> None:
    db, project, root = env
    check_by_study(db, project, "foo.xlsx", "foo.nc")
    (root / "foo.xlsx").write_bytes(b"an earlier network")
    stamp_record(project, "foo.record", name="foo", source_path="foo.xlsx")
    write_nc(root / "foo.nc")

    reconcile(project)

    assert read_stamp(root / "foo.record").source_path == "foo.nc"
    assert [(e.path, e.state) for e in scan(db, project, live=False).entries] == [
        ("foo.record", "ready")
    ]


def test_a_broken_nc_file_keeps_the_record_made_from_an_excel_file(env) -> None:
    db, project, root = env
    check_by_study(db, project, "foo.xlsx", "foo.nc")
    (root / "foo.xlsx").write_bytes(b"an earlier network")
    stamp_record(project, "foo.record", name="foo", source_path="foo.xlsx")
    clashing_network_file(root / "foo.nc")

    reconcile(project)

    assert [(e.path, e.state) for e in scan(db, project, live=False).entries] == [
        ("foo.record", "failed")
    ]
    assert read_stamp(root / "foo.record").source_path == "foo.xlsx"


def test_an_hdf5_file_in_a_project_folder_is_never_opened(
    env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project, root = env
    marker = tmp_path / "ran"

    class Payload:
        def __reduce__(self):
            return Path.touch, (marker,)

    with h5py.File(root / "crafted.h5", "w") as f:
        f.create_group("network").attrs["stored"] = np.bytes_(
            pickle.dumps(Payload(), protocol=0)
        )

    def opened(*_args, **_kwargs):
        pytest.fail("the HDF5 file was opened")

    monkeypatch.setattr(h5py, "File", opened)
    monkeypatch.setattr(netCDF4, "Dataset", opened)

    reconcile(project)

    listing = scan(db, project, live=False)
    assert listing.entries == []
    assert not listing.due
    assert verdicts(db, project) == {}
    assert not marker.exists()


def test_a_staged_file_converts_beside_its_source_and_the_staging_goes(
    env, tmp_path: Path
) -> None:
    db, project, root = env
    stage_file(project, write_nc(tmp_path / "grid.nc"))

    reconcile(project)

    assert (root / "networks" / "grid.record").is_dir()
    assert (root / "networks" / "grid.nc").is_file()
    assert read_stamp(root / "networks" / "grid.record").origin == "upload"
    assert list_staged_uploads(project) == []
    assert verdicts(db, project) == {}
    assert [
        (e.path, e.state, e.origin) for e in scan(db, project, live=False).entries
    ] == [("networks/grid.record", "ready", "upload")]


def test_an_upload_read_while_half_overwritten_stays_an_upload(
    env, tmp_path: Path
) -> None:
    db, project, root = env
    stage_file(project, write_nc(tmp_path / "grid.nc"))
    reconcile(project)
    source = root / "networks" / "grid.nc"

    source.write_bytes(source.read_bytes()[:100])
    reconcile(project)
    write_nc(source, "rewritten")
    reconcile(project)

    assert [
        (e.path, e.state, e.origin) for e in scan(db, project, live=False).entries
    ] == [("networks/grid.record", "ready", "upload")]


def test_a_second_staged_file_of_the_same_name_lands_at_the_next_free_name(
    env, tmp_path: Path
) -> None:
    _db, project, root = env
    source = write_nc(tmp_path / "grid.nc")
    stage_file(project, source)
    reconcile(project)
    stage_file(project, source)

    reconcile(project)

    assert (root / "networks" / "grid.record").is_dir()
    assert (root / "networks" / "grid-2.record").is_dir()
    assert (root / "networks" / "grid-2.nc").is_file()


def test_a_transient_upload_failure_keeps_the_staging_for_the_retry(
    env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db, project, root = env
    stage_file(project, write_nc(tmp_path / "grid.nc"))

    with monkeypatch.context() as mp:
        raising(mp, UnavailableError("disk full"))
        reconcile(project, retry_delays=(0.0, 0.0))

    verdict = verdicts(db, project)[staged_key("grid.nc")]
    assert (verdict.transient, verdict.attempts) == (True, 1)
    assert len(list_staged_uploads(project)) == 1
    assert not (root / "networks" / "grid.nc").exists()

    reconcile(project, retry_delays=(0.0, 0.0))

    assert (root / "networks" / "grid.record").is_dir()
    assert list_staged_uploads(project) == []
    assert verdicts(db, project) == {}


def test_a_failed_publish_request_does_not_convert_the_upload_twice(
    env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _db, project, root = env
    stage_file(project, write_nc(tmp_path / "grid.nc"))

    def boom(*_a, **_k):
        raise OSError("db gone")

    monkeypatch.setattr(reconcile_module, "request_publish", boom)
    reconcile(project)

    assert list_staged_uploads(project) == []
    assert (root / "networks" / "grid.record").is_dir()


def test_a_staging_with_no_file_is_swept(env) -> None:
    _db, project, _root = env
    upload_id, path = stage_upload(project, "gone.nc")
    age_partial(path)

    reconcile(project)

    assert not path.parent.exists()
    assert upload_id


def test_a_file_still_receiving_is_neither_listed_nor_claimed(env) -> None:
    db, project, _root = env
    _upload_id, path = stage_upload(project, "grid.nc")
    partial_upload_path(path).write_bytes(b"half")

    assert list_staged_uploads(project) == []
    reconcile(project)

    assert verdicts(db, project) == {}
    assert partial_upload_path(path).read_bytes() == b"half"


def test_a_run_finalize_pass_leaves_staged_uploads_unclaimed(
    env, tmp_path: Path
) -> None:
    db, project, root = env
    run = add_live_run(db, project, RunStatus.RUNNING)
    stage_file(project, write_nc(tmp_path / "grid.nc"))

    reconcile(project, run=run)

    assert verdicts(db, project) == {}
    assert len(list_staged_uploads(project)) == 1

    run.status = RunStatus.COMPLETED
    db.commit()
    reconcile(project)

    assert (root / "networks" / "grid.record").is_dir()


def test_entry_rescans_for_an_upload_staged_during_the_pass(
    env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db, project, root = env
    write_nc(root / "study.nc")
    queue.enqueue(db, "reconcile", project.id, group_key=None)
    db.commit()
    real = reconcile_module.reconcile

    def staging_midway(*args, **kwargs):
        seen = real(*args, **kwargs)
        # Not converted by this pass: it landed after the pass listed.
        stage_file(project, write_nc(tmp_path / "late.nc"))
        return seen

    monkeypatch.setattr(worker_reconcile, "reconcile", staging_midway)

    assert entry(project.id) == 0

    assert queue.open_job(db, "reconcile", project.id) is not None


def test_entry_opens_no_follow_up_for_work_the_pass_saw(
    env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db, project, _root = env
    stage_file(project, write_nc(tmp_path / "grid.nc"))
    queue.enqueue(db, "reconcile", project.id, group_key=None)
    db.commit()

    with monkeypatch.context() as mp:
        raising(mp, UnavailableError("disk full"))
        assert entry(project.id, retry_delays=(0.0, 0.0)) == 0

    assert queue.open_job(db, "reconcile", project.id) is None


def test_a_run_stamps_the_records_of_sources_written_after_it_started(env) -> None:
    db, project, root = env
    check_by_study(db, project, "old.nc", "new.nc")
    run = add_live_run(db, project, RunStatus.RUNNING)
    run.started_at = datetime.now(UTC).replace(tzinfo=None)
    db.commit()
    write_nc(root / "old.nc")
    past = (datetime.now(UTC) - timedelta(hours=1)).timestamp()
    os.utime(root / "old.nc", (past, past))
    write_nc(root / "new.nc")

    reconcile(project, run=run)

    assert read_stamp(root / "old.record").run_id is None
    assert read_stamp(root / "new.record").run_id == str(run.id)


def test_entry_closes_the_job_and_reconciles(env) -> None:
    db, project, root = env
    check_by_study(db, project, "study.nc")
    write_nc(root / "study.nc")
    queue.enqueue(db, "reconcile", project.id, group_key=None)
    db.commit()

    assert entry(project.id) == 0

    assert (root / "study.record").is_dir()
    assert verdicts(db, project) == {}
    assert [e.state for e in scan(db, project, live=False).entries] == ["ready"]
    assert queue.open_job(db, "reconcile", project.id) is None


def test_entry_closes_the_job_of_a_missing_project(env) -> None:
    db, _project, _root = env
    ghost = uuid.uuid4()
    queue.enqueue(db, "reconcile", ghost, group_key=None)
    db.commit()

    assert entry(ghost) == 0

    assert queue.open_job(db, "reconcile", ghost) is None


def test_entry_gives_up_past_the_attempts_cap(
    env, caplog: pytest.LogCaptureFixture
) -> None:
    db, project, root = env
    write_nc(root / "study.nc")
    job = queue.enqueue(db, "reconcile", project.id, group_key=None)
    job.attempts = queue.TASK_ATTEMPTS_CAP + 1
    db.commit()

    with caplog.at_level("WARNING"):
        assert entry(project.id) == 0

    assert (
        f"Reconcile gave up after {queue.TASK_ATTEMPTS_CAP + 1} attempts" in caplog.text
    )
    assert not (root / "study.record").exists()
    db.expire_all()
    assert db.scalars(select(Job).where(Job.kind == "reconcile")).one().done_at


def test_deleting_a_failed_upload_clears_its_verdict(env) -> None:
    from pypsa_app.backend.errors import NotFoundError
    from pypsa_app.backend.services.networks.records import delete_network
    from tests.support.users import editor_access

    db, project, _root = env
    db.add(
        NetworkSourceVerdict(
            project_id=project.id,
            path=staged_key("grid.nc"),
            size=1,
            mtime_ns=1,
            kind=VerdictKind.FAILED,
            detail="bad",
            origin=SourceOrigin.UPLOAD,
        )
    )
    db.commit()
    access = editor_access(project)

    message = delete_network(access, "networks/grid.nc")

    assert message.message == "Network grid deleted successfully"
    assert verdicts(db, project) == {}
    with pytest.raises(NotFoundError):
        delete_network(access, "networks/grid.nc")


def test_a_failed_upload_leaves_the_users_file_of_its_name_alone(
    env, tmp_path: Path
) -> None:
    db, project, root = env
    write_nc(root / "networks/grid.nc")
    bad = tmp_path / "grid.nc"
    bad.write_bytes(b"not a network")
    stage_file(project, bad)

    reconcile(project)
    reconcile(project)

    assert {
        (e.path, e.state, e.origin) for e in scan(db, project, live=False).entries
    } == {
        ("networks/grid.record", "available", "converted"),
        ("networks/grid.nc", "failed", "upload"),
    }


def test_a_reupload_of_a_failed_name_is_tried_again(env, tmp_path: Path) -> None:
    db, project, root = env
    bad = tmp_path / "bad" / "grid.nc"
    bad.parent.mkdir()
    bad.write_bytes(b"not a network")
    stage_file(project, bad)
    reconcile(project)
    assert verdicts(db, project)[staged_key("grid.nc")].transient is False
    good = write_nc(tmp_path / "good" / "grid.nc")
    access = Access(
        db.scalar(select(User).where(User.username == "system")),
        project,
        role=ProjectRole.OWNER,
    )

    ingest.stage_upload_file(db, access, "grid.nc", [good.read_bytes()])
    reconcile(project)

    assert (root / "networks" / "grid.record").is_dir()
    assert verdicts(db, project) == {}


def test_an_upload_is_claimed_over_a_final_verdict_that_is_no_upload_failure(
    env, tmp_path: Path
) -> None:
    db, project, root = env
    set_verdict(
        db,
        project,
        "networks/grid.nc",
        NetworkSourceVerdict(
            size=1, mtime_ns=1, kind=VerdictKind.NOT_NETWORK, detail="no"
        ),
    )
    stage_file(project, write_nc(tmp_path / "grid.nc"))

    reconcile(project)

    assert (root / "networks" / "grid.record").is_dir()


def test_a_second_claimant_with_a_stale_scan_is_refused(env) -> None:
    db, project, root = env
    source = write_nc(root / "study.nc")
    stat = source.stat()
    stale_scan = scan(db, project, live=False)
    assert [s.path for s in stale_scan.due_sources] == ["study.nc"]

    first = reconcile_module._claim(
        project,
        "study.nc",
        size=stat.st_size,
        mtime_ns=stat.st_mtime_ns,
        origin=SourceOrigin.CONVERTED,
        by_stat=True,
        retry_delays=reconcile_module.CONVERSION_RETRY_DELAYS,
    )
    second = reconcile_module._claim(
        project,
        "study.nc",
        size=stat.st_size,
        mtime_ns=stat.st_mtime_ns,
        origin=SourceOrigin.CONVERTED,
        by_stat=True,
        retry_delays=reconcile_module.CONVERSION_RETRY_DELAYS,
    )

    assert first is not None
    assert second is None
    assert verdicts(db, project)["study.nc"].attempts == 1


def states(db: Session, project: Project) -> dict[str, str]:
    return {e.path: e.state for e in scan(db, project, live=False).entries}


def records(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*.record")}


def bind_model(db: Session, project: Project) -> None:
    project.model_id = "pypsa-eur"
    db.commit()


def ask(db: Session, project: Project, root: Path, rel: str) -> None:
    record_verdict(
        db,
        project,
        root,
        rel,
        kind=VerdictKind.FAILED,
        transient=True,
        attempts=0,
        retry_at=None,
    )


def test_a_run_converts_its_results_and_lists_its_steps(env) -> None:
    db, project, root = env
    bind_model(db, project)
    run = add_live_run(db, project)
    results = [f"results/r/networks/solved_{year}" for year in (2030, 2040)]
    steps = [f"resources/r/networks/step_{i}" for i in range(3)]
    for stem in results + steps:
        write_nc(root / f"{stem}.nc")

    reconcile(project, run=run)

    assert records(root) == {f"{stem}.record" for stem in results}
    assert states(db, project) == {
        **{f"{stem}.record": "ready" for stem in results},
        **{f"{stem}.record": "available" for stem in steps},
    }
    assert scan(db, project, live=False).due is False


def run_ids(db: Session, project: Project) -> dict[str, tuple[str, str | None]]:
    return {
        e.path: (e.state, e.run_id and str(e.run_id))
        for e in scan(db, project, live=False).entries
    }


def test_a_step_converted_later_stays_under_its_run(env) -> None:
    db, project, root = env
    run = add_live_run(db, project)
    finish_writing(db, run, "step.nc", "broken.nc")
    write_nc(root / "step.nc")
    write_nc(root / "broken.nc")
    record_verdict(db, project, root, "broken.nc", kind=VerdictKind.FAILED)
    reconcile(project, run=None)
    failed = {"broken.record": ("failed", str(run.id))}
    assert run_ids(db, project) == {
        **failed,
        "step.record": ("available", str(run.id)),
    }

    ask(db, project, root, "step.nc")
    assert run_ids(db, project)["step.record"] == ("converting", str(run.id))
    reconcile(project)

    assert run_ids(db, project) == {**failed, "step.record": ("ready", str(run.id))}


def test_an_ask_for_an_upload_goes_with_its_deleted_source(env) -> None:
    db, project, root = env
    write_nc(root / "networks" / "foo.nc")
    record_verdict(
        db,
        project,
        root,
        "networks/foo.nc",
        kind=VerdictKind.FAILED,
        transient=True,
        attempts=0,
        origin=SourceOrigin.UPLOAD,
    )
    (root / "networks" / "foo.nc").unlink()

    reconcile(project)

    assert verdicts(db, project) == {}
    assert scan(db, project, live=False).entries == []


def test_a_file_the_delivery_kept_gets_no_run(env) -> None:
    db, project, root = env
    run = add_live_run(db, project)
    finish_writing(db, run, "step.nc")
    write_nc(root / "step.nc")
    run.files_not_applied = ["step.nc"]
    db.commit()

    reconcile(project, run=None)
    assert run_ids(db, project) == {"step.record": ("available", None)}
    ask(db, project, root, "step.nc")
    reconcile(project)

    assert read_stamp(root / "step.record").run_id is None


@pytest.mark.parametrize("not_applied", [frozenset(), frozenset({"step.nc"})])
def test_a_later_run_stamps_an_older_source_with_its_producer(env, not_applied) -> None:
    db, project, root = env
    producer = add_live_run(db, project)
    finish_writing(db, producer, "step.nc")
    write_nc(root / "step.nc")
    check_by_study(db, project, "step.nc")
    later = add_live_run(db, project)
    later.started_at = datetime.now(UTC).replace(tzinfo=None) + timedelta(minutes=1)
    db.commit()

    reconcile(project, run=later, not_applied=not_applied)

    expected = None if not_applied else str(producer.id)
    assert read_stamp(root / "step.record").run_id == expected


def test_a_copied_record_does_not_hide_the_producing_run(env) -> None:
    db, project, root = env
    write_nc(root / "step.nc")
    convert_in_place(project, "step.nc")
    # Sorts ahead of the converting entry and still names the same source.
    shutil.copytree(root / "step.record", root / "a_copy.record")
    run = add_live_run(db, project)
    finish_writing(db, run, "step.nc")
    write_nc(root / "step.nc", name="rewritten")
    ask(db, project, root, "step.nc")

    reconcile(project)

    assert read_stamp(root / "step.record").run_id == str(run.id)


def test_a_folder_without_a_model_converts_nothing(env) -> None:
    db, project, root = env
    for i in range(20):
        write_nc(root / f"old/net_{i}.nc")

    reconcile(project)

    assert records(root) == set()
    assert set(states(db, project).values()) == {"available"}
    assert len(states(db, project)) == 20
    listed = scan(db, project, live=False)
    assert (listed.due, listed.due_sources) == (False, [])
    assert {v.kind for v in verdicts(db, project).values()} == {VerdictKind.NETWORK}


def test_a_path_a_study_run_checks_is_converted(env) -> None:
    db, project, root = env
    study_run(db, study=study_of(db, project), verify=[("solved", "./out//checked.nc")])
    write_nc(root / "out/checked.nc")
    write_nc(root / "out/other.nc")

    reconcile(project)

    assert records(root) == {"out/checked.record"}
    assert states(db, project)["out/other.record"] == "available"


def test_a_file_rewritten_after_its_study_run_settled_becomes_available(env) -> None:
    db, project, root = env
    run = study_run(db, study=study_of(db, project), verify=[("solved", "step.nc")])
    source = write_nc(root / "step.nc")
    settled = datetime.now(UTC).replace(tzinfo=None) + timedelta(hours=1)
    db.get(StudyRun, run.id).settled_at = settled
    db.commit()
    reconcile(project)
    assert states(db, project) == {"step.record": "ready"}

    later = (settled + timedelta(hours=1)).replace(tzinfo=UTC).timestamp()
    os.utime(source, (later, later))
    reconcile(project)

    assert states(db, project) == {"step.record": "available"}


def test_a_changed_step_becomes_available_and_loses_its_record(env) -> None:
    db, project, root = env
    write_nc(root / "step.nc")
    write_nc(root / "kept.nc")
    convert_in_place(project, "step.nc")
    convert_in_place(project, "kept.nc")
    write_nc(root / "step.nc", name="changed again")

    reconcile(project)

    assert records(root) == {"kept.record"}
    assert states(db, project) == {"kept.record": "ready", "step.record": "available"}
    assert scan(db, project, live=False).due is False


def test_a_changed_source_that_is_no_network_any_more_loses_its_record(env) -> None:
    db, project, root = env
    write_nc(root / "step.nc")
    convert_in_place(project, "step.nc")
    cutout_stub_nc(root / "step.nc")

    reconcile(project)

    assert records(root) == set()
    assert states(db, project) == {}


def test_a_copied_record_is_not_outdated(env) -> None:
    _db, project, root = env
    write_nc(root / "study.nc")
    convert_in_place(project, "study.nc")
    shutil.copytree(root / "study.record", root / "copy.record")
    write_nc(root / "study.nc", name="changed again")
    write_nc(root / "copy.nc")

    reconcile(project)

    assert records(root) == {"copy.record"}


def test_an_outdated_record_that_is_current_again_is_kept(env) -> None:
    db, project, root = env
    write_nc(root / "step.nc")
    convert_in_place(project, "step.nc")
    listing = replace(scan(db, project, live=False), outdated=["step.record"])

    reconcile_module._sweep(project, listing)

    assert records(root) == {"step.record"}


def test_a_changed_upload_is_converted_again(env, tmp_path: Path) -> None:
    _db, project, root = env
    stage_file(project, write_nc(tmp_path / "grid.nc"))
    reconcile(project)
    before = read_stamp(root / "networks/grid.record")
    write_nc(root / "networks/grid.nc", name="changed again")

    reconcile(project)

    after = read_stamp(root / "networks/grid.record")
    assert (before.origin, after.origin) == ("upload", "upload")
    assert after.source_size != before.source_size or (
        after.source_mtime_ns != before.source_mtime_ns
    )


def test_a_changed_file_of_a_failed_upload_is_converted_again(env) -> None:
    db, project, root = env
    write_nc(root / "networks/grid.nc")
    set_verdict(
        db,
        project,
        "networks/grid.nc",
        NetworkSourceVerdict(
            size=1, mtime_ns=1, kind=VerdictKind.FAILED, origin=SourceOrigin.UPLOAD
        ),
    )

    reconcile(project)

    assert read_stamp(root / "networks/grid.record").origin == "upload"


def test_an_asked_network_is_converted(env) -> None:
    db, project, root = env
    write_nc(root / "step.nc")
    reconcile(project)
    ask(db, project, root, "step.nc")
    assert states(db, project) == {"step.record": "converting"}

    reconcile(project)

    assert states(db, project) == {"step.record": "ready"}


def test_asking_for_an_unchecked_data_file_leaves_no_failure(env) -> None:
    db, project, root = env
    cutout_stub_nc(root / "cutout.nc")
    ask(db, project, root, "cutout.nc")

    reconcile(project)

    assert verdicts(db, project)["cutout.nc"].kind is VerdictKind.NOT_NETWORK
    assert states(db, project) == {}


def test_the_head_check_never_overwrites_an_ask(env) -> None:
    db, project, root = env
    write_nc(root / "step.nc")
    (source,) = scan(db, project, live=False).due_sources
    ask(db, project, root, "step.nc")

    assert reconcile_module._sniff(project, source)

    assert verdicts(db, project)["step.nc"].kind is VerdictKind.FAILED


def unasked_network(db: Session, project: Project, root: Path, rel: str) -> None:
    write_nc(root / rel)
    record_verdict(db, project, root, rel, kind=VerdictKind.NETWORK)


def test_an_ask_made_during_a_pass_is_converted_next(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project, root = env
    check_by_study(db, project, "a.nc", "b.nc")
    write_nc(root / "a.nc")
    write_nc(root / "b.nc")
    unasked_network(db, project, root, "z.nc")

    def ask_z(name: str) -> None:
        if name == "a.nc":
            ask(db, project, root, "z.nc")

    names = converting(monkeypatch, ask_z)

    reconcile(project)

    assert names == ["a.nc", "z.nc", "b.nc"]


def test_an_ask_is_converted_between_two_staged_uploads(
    env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db, project, root = env
    unasked_network(db, project, root, "z.nc")
    stage_file(project, write_nc(tmp_path / "one.nc"))
    stage_file(project, write_nc(tmp_path / "two.nc"))
    asked: list[str] = []

    def ask_z(name: str) -> None:
        if not asked:
            asked.append(name)
            ask(db, project, root, "z.nc")

    names = converting(monkeypatch, ask_z)

    reconcile(project)

    assert names[1] == "z.nc"
    assert sorted(names) == ["one.nc", "two.nc", "z.nc"]


def test_a_pass_ends_when_an_asked_source_keeps_failing(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project, root = env
    unasked_network(db, project, root, "z.nc")
    ask(db, project, root, "z.nc")
    calls = raising(monkeypatch, UnavailableError("disk full"))

    reconcile(project, retry_delays=(0.0, 0.0))

    assert len(calls) == 1


def test_a_finalize_pass_leaves_a_claimed_ask_to_the_job(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project, root = env
    unasked_network(db, project, root, "step.nc")
    ask(db, project, root, "step.nc")
    run = add_live_run(db, project, RunStatus.COMPLETED)

    def run_ends(_name: str) -> None:
        if len(names) == 1:
            age_verdict(db, project, "step.nc")
            reconcile(project, run=run)

    names = converting(monkeypatch, run_ends)

    reconcile(project)

    assert names == ["step.nc"]


def started_run(db: Session, project: Project) -> None:
    run = add_live_run(db, project, RunStatus.RUNNING)
    run.started_at = datetime.now(UTC).replace(tzinfo=None)
    db.commit()


def age_file(path: Path) -> None:
    past = (datetime.now(UTC) - timedelta(hours=1)).timestamp()
    os.utime(path, (past, past))


def test_a_live_run_lets_only_old_asked_networks_convert(
    env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db, project, root = env
    check_by_study(db, project, "ahead.nc")
    write_nc(root / "ahead.nc")
    write_nc(root / "old.nc")
    age_file(root / "old.nc")
    write_nc(root / "unchecked.nc")
    age_file(root / "unchecked.nc")
    convert_in_place(project, "ahead.nc")
    (root / "ahead.nc").unlink()
    check_by_study(db, project, "due.nc")
    write_nc(root / "due.nc")
    age_file(root / "due.nc")
    stage_file(project, write_nc(tmp_path / "up.nc"))
    started_run(db, project)
    write_nc(root / "new.nc")
    ask(db, project, root, "old.nc")
    ask(db, project, root, "new.nc")
    queue.enqueue(db, "reconcile", project.id, group_key=None)
    db.commit()
    names = converting(monkeypatch)

    assert entry(project.id) == 0

    assert names == ["old.nc"]
    assert records(root) == {"ahead.record", "old.record"}
    assert set(verdicts(db, project)) == {"new.nc"}
    assert len(list_staged_uploads(project)) == 1
    # Nothing is due before the run ends, so no job waits to spin on it.
    assert queue.open_job(db, "reconcile", project.id) is None
    assert scan(db, project, live=True).due is False


def test_a_queued_run_holds_back_no_asked_network(env) -> None:
    db, project, root = env
    add_live_run(db, project, RunStatus.QUEUED)
    write_nc(root / "z.nc")

    with pytest.raises(NetworkConvertingError):
        open_network(db, project, "z.record")
    assert entry(project.id) == 0

    assert records(root) == {"z.record"}


def test_a_run_starting_during_a_pass_stops_the_ahead_work(
    env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db, project, root = env
    check_by_study(db, project, "a.nc", "b.nc")
    write_nc(root / "a.nc")
    write_nc(root / "b.nc")
    stage_file(project, write_nc(tmp_path / "up.nc"))

    names = converting(monkeypatch, lambda _name: started_run(db, project))

    seen = reconcile(project)

    assert names == ["a.nc"]
    # The skipped one is not seen, so an ask for it still opens a job.
    assert seen == {"a.nc"}
    assert len(list_staged_uploads(project)) == 1


@pytest.mark.parametrize("live", [False, True])
def test_a_pass_drops_an_ask_for_a_current_record(env, *, live: bool) -> None:
    db, project, root = env
    write_nc(root / "z.nc")
    age_file(root / "z.nc")
    convert_in_place(project, "z.nc")
    if live:
        started_run(db, project)
    # As left by an open that listed the source just before it was converted.
    ask(db, project, root, "z.nc")

    reconcile(project)

    assert verdicts(db, project) == {}
