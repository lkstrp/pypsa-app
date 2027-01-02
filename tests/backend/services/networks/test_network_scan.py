"""The network scan reads a workdir into listing entries and writes nothing."""

from __future__ import annotations

import os
import shutil
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from pypsa_app.backend.database import db_now
from pypsa_app.backend.models import (
    Job,
    NetworkSourceVerdict,
    RunStatus,
    SourceOrigin,
    User,
    VerdictKind,
)
from pypsa_app.backend.schemas.network import ProjectNetworkListResponse
from pypsa_app.backend.services.networks import scan as scan_module
from pypsa_app.backend.services.networks.scan import (
    enqueue_reconcile,
    list_networks,
    ready_networks,
    scan,
)
from pypsa_app.backend.services.networks.verdicts import set_verdict
from pypsa_app.backend.workdir import uploads as workdir_uploads
from pypsa_app.backend.workdir.networks import scan_networks
from pypsa_app.backend.workdir.paths import project_dir, store_dir
from pypsa_app.backend.workdir.uploads import (
    finish_staged_upload,
    partial_upload_path,
    stage_upload,
)
from runner.plugin.pypsa_app_snapshot._walk import save_state
from runner.sitetier import tier_root
from tests.support.file_names import skip_if_name_refused
from tests.support.git import mark_checkout
from tests.support.networks import (
    add_network,
    add_two_good,
    age_partial,
    age_verdict,
    cutout_stub_nc,
    record_verdict,
    skip_unless_case_sensitive,
    staged,
    stamp_record,
    write_nc,
)
from tests.support.users import add_project
from tests.support.workdir import add_live_run

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project


@pytest.fixture
def env(db: Session, monkeypatch: pytest.MonkeyPatch) -> tuple[Session, Project, Path]:
    # Records here are written a moment before the scan looks at them.
    monkeypatch.setattr(scan_module, "ORPHAN_GRACE_SECONDS", 0.0)
    system = db.scalar(select(User).where(User.username == "system"))
    project = add_project(db, system)
    root = project_dir(project)
    mark_checkout(root)
    return db, project, root


def snapshot(db: Session, project: Project, root: Path) -> tuple[dict, list]:
    files = {
        str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()
    }
    db.expire_all()
    rows = sorted(
        (
            row.path,
            row.size,
            row.mtime_ns,
            row.kind,
            row.detail,
            row.transient,
            row.attempts,
            row.retry_at,
            row.origin,
        )
        for row in db.scalars(
            select(NetworkSourceVerdict).where(
                NetworkSourceVerdict.project_id == project.id
            )
        )
    )
    return files, rows


def open_reconcile_jobs(db: Session, project: Project) -> list[Job]:
    db.expire_all()
    return list(
        db.scalars(
            select(Job).where(
                Job.kind == "reconcile",
                Job.ref_id == project.id,
                Job.done_at.is_(None),
            )
        )
    )


def seed_every_kind_of_work(db: Session, project: Project, root: Path) -> None:
    write_nc(root / "unsniffed.nc")
    write_nc(root / "failed.nc")
    record_verdict(
        db,
        project,
        root,
        "failed.nc",
        kind=VerdictKind.FAILED,
        detail="disk full; it will be retried",
        transient=True,
        attempts=1,
        retry_at=db_now(timedelta(seconds=-5)),
    )
    add_network(project, rel="networks/orphan.record")
    staged(project, "up.nc")


def test_a_scan_writes_nothing_and_listing_opens_one_reconcile_job(env) -> None:
    db, project, root = env
    seed_every_kind_of_work(db, project, root)
    before = snapshot(db, project, root)

    listing = scan(db, project, live=False)

    assert [s.path for s in listing.due_sources] == ["failed.nc", "unsniffed.nc"]
    assert listing.orphans == ["networks/orphan.record"]
    assert sorted(u.filename for u in listing.uploads) == ["up.nc"]
    assert listing.due
    assert snapshot(db, project, root) == before
    assert open_reconcile_jobs(db, project) == []

    list_networks(db, project)
    assert len(open_reconcile_jobs(db, project)) == 1
    assert snapshot(db, project, root) == before

    list_networks(db, project)
    assert len(open_reconcile_jobs(db, project)) == 1
    assert len(db.scalars(select(Job)).all()) == 1


def test_enqueue_reconcile_reports_whether_it_opened_a_job(env) -> None:
    db, project, _root = env

    assert enqueue_reconcile(db, project.id) is True
    assert enqueue_reconcile(db, project.id) is False


def test_a_live_run_lists_the_same_entries_with_nothing_due(env) -> None:
    db, project, root = env
    seed_every_kind_of_work(db, project, root)
    idle = scan(db, project, live=False)
    add_live_run(db, project, RunStatus.RUNNING)

    live = scan(db, project, live=True)
    listed = list_networks(db, project)

    assert live.entries == idle.entries
    assert listed.data == idle.entries
    assert not live.due
    assert (live.due_sources, live.orphans, live.uploads, live.stale) == (
        [],
        [],
        [],
        [],
    )
    assert open_reconcile_jobs(db, project) == []


def test_a_staged_upload_lists_converting_in_the_networks_folder(env) -> None:
    db, project, _root = env
    staged(project, "grid.nc")

    entries = scan(db, project, live=False).entries

    assert [(e.path, e.state, e.name, e.origin) for e in entries] == [
        ("networks/grid.nc", "converting", "grid", "upload")
    ]


def test_an_upload_failure_verdict_lists_failed_at_its_path(env) -> None:
    db, project, _root = env
    set_verdict(
        db,
        project,
        "networks/grid.nc",
        NetworkSourceVerdict(
            size=1,
            mtime_ns=1,
            kind=VerdictKind.FAILED,
            detail="the file is no network",
            origin=SourceOrigin.UPLOAD,
        ),
    )

    entries = scan(db, project, live=False).entries

    assert [(e.path, e.state, e.error, e.origin) for e in entries] == [
        ("networks/grid.nc", "failed", "the file is no network", "upload")
    ]


def test_a_staging_with_no_file_or_a_failed_verdict_is_stale(env) -> None:
    db, project, root = env
    empty = staged(project, "gone.nc")
    failed = staged(project, "bad.nc")
    set_verdict(
        db,
        project,
        "networks/bad.nc",
        NetworkSourceVerdict(
            size=1,
            mtime_ns=1,
            kind=VerdictKind.FAILED,
            detail="bad",
            origin=SourceOrigin.UPLOAD,
        ),
    )
    for path in (p for p in root.rglob("gone.nc") if p.is_file()):
        path.unlink()

    listing = scan(db, project, live=False)

    assert sorted(listing.stale) == sorted([empty, failed])
    assert listing.uploads == []


def test_a_file_still_streaming_is_neither_due_nor_stale(env) -> None:
    db, project, _root = env
    upload_id, path = stage_upload(project, "big.nc")
    partial_upload_path(path).write_bytes(b"half")

    mid = scan(db, project, live=False)

    assert mid.uploads == []
    assert mid.stale == []
    path_parent = path.parent
    assert path_parent.is_dir()
    finish_staged_upload(path)
    done = scan(db, project, live=False)
    assert [u.upload_id for u in done.uploads] == [upload_id]


def test_an_unsniffed_source_and_a_failed_one_before_retry_list_as_expected(
    env,
) -> None:
    db, project, root = env
    write_nc(root / "study.nc")
    record_verdict(
        db,
        project,
        root,
        "study.nc",
        kind=VerdictKind.FAILED,
        detail="disk full; it will be retried",
        transient=True,
        attempts=1,
        retry_at=db_now(timedelta(seconds=300)),
    )

    early = scan(db, project, live=False)
    assert [e.state for e in early.entries] == ["converting"]
    assert early.due_sources == []

    age_verdict(db, project, "study.nc")
    due = scan(db, project, live=False)
    assert [s.path for s in due.due_sources] == ["study.nc"]


def test_a_permanent_failure_lists_failed_with_its_detail(env) -> None:
    db, project, root = env
    write_nc(root / "study.nc")
    record_verdict(
        db, project, root, "study.nc", kind=VerdictKind.FAILED, detail="unreadable"
    )

    listing = scan(db, project, live=False)

    assert [(e.state, e.error) for e in listing.entries] == [("failed", "unreadable")]
    assert listing.due_sources == []


def test_a_second_source_for_a_claimed_record_fails(env) -> None:
    db, project, root = env
    skip_unless_case_sensitive(root)
    write_nc(root / "foo.nc")
    write_nc(root / "foo.NC")

    entries = {e.path: e for e in scan(db, project, live=False).entries}

    # foo.NC sorts first, so it claims the record.
    assert entries["foo.NC"].state == "converting"
    assert entries["foo.nc"].state == "failed"
    assert (
        entries["foo.nc"].error == "another network file already converts to foo.record"
    )


def test_a_not_network_verdict_hides_the_cutout_and_frees_the_record_path(env) -> None:
    db, project, root = env
    skip_unless_case_sensitive(root)
    cutout_stub_nc(root / "foo.NC")
    record_verdict(db, project, root, "foo.NC", kind=VerdictKind.NOT_NETWORK)
    write_nc(root / "foo.nc")

    entries = {e.path: e for e in scan(db, project, live=False).entries}

    assert set(entries) == {"foo.nc"}
    assert entries["foo.nc"].state == "converting"


@pytest.mark.parametrize(
    "source_path",
    [
        pytest.param("../outside.xlsx", id="dot-dot"),
        pytest.param("{root}/old.xlsx", id="absolute"),
        pytest.param(".hidden/old.xlsx", id="dot-folder"),
        pytest.param("away/outside.xlsx", id="parent-leaves-project"),
        pytest.param("shared/old.xlsx", id="parent-links-into-store"),
        pytest.param("results/\0.xlsx", id="nul-name"),
        pytest.param("res\0ults/old.xlsx", id="nul-folder"),
        pytest.param("x" * 300 + "/old.xlsx", id="name-too-long"),
    ],
)
def test_a_stamp_cannot_make_a_file_outside_the_visible_project_count(
    env, source_path: str
) -> None:
    db, project, root = env
    for path in (root.parent / "outside.xlsx", root / "old.xlsx"):
        path.write_bytes(b"sheet")
    (root / ".hidden").mkdir()
    (root / ".hidden" / "old.xlsx").write_bytes(b"sheet")
    (root / "away").symlink_to(root.parent)
    stored = store_dir() / "sub"
    stored.mkdir(parents=True, exist_ok=True)
    (stored / "old.xlsx").write_bytes(b"sheet")
    (root / "shared").symlink_to(stored)
    stamp_record(
        project,
        "kept.record",
        name="kept",
        source_path=source_path.replace("{root}", str(root)),
    )

    listing = scan(db, project, live=False)

    assert listing.orphans == ["kept.record"]
    assert listing.entries == []


@pytest.mark.parametrize("target", ["results/gone.nc", "../outside.nc"])
def test_a_source_link_that_shows_no_file_leaves_an_orphan(env, target: str) -> None:
    db, project, root = env
    (root.parent / "outside.nc").write_bytes(b"network")
    (root / "latest.nc").symlink_to(root / target)
    stamp_record(project, "latest.record", name="latest", source_path="latest.nc")

    listing = scan(db, project, live=False)

    assert listing.orphans == ["latest.record"]
    assert listing.entries == []


def test_a_stampless_workflow_record_is_ready_and_never_an_orphan(
    env, make_record
) -> None:
    db, project, root = env
    make_record(root / "networks" / "mine.record")

    listing = scan(db, project, live=False)

    assert listing.orphans == []
    assert not listing.due
    assert [(e.path, e.state, e.origin) for e in listing.entries] == [
        ("networks/mine.record", "ready", "workflow")
    ]
    assert [e.path for e in ready_networks(db, project)] == ["networks/mine.record"]


def test_a_partial_file_past_the_grace_makes_the_staging_stale(env) -> None:
    db, project, _root = env
    upload_id, path = stage_upload(project, "abandoned.nc")
    age_partial(path)

    listing = scan(db, project, live=False)

    assert listing.stale == [upload_id]
    assert listing.uploads == []


def test_an_upload_finishing_during_the_scan_is_not_stale(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project, _root = env
    upload_id, path = stage_upload(project, "racing.nc")
    partial_upload_path(path).write_bytes(b"x")
    real = workdir_uploads.list_staging_ids

    def ids_then_finish(proj):
        ids = real(proj)
        finish_staged_upload(path)
        return ids

    monkeypatch.setattr(workdir_uploads, "list_staging_ids", ids_then_finish)

    listing = scan(db, project, live=False)

    assert listing.stale == []
    assert [u.upload_id for u in listing.uploads] == [upload_id]


def test_a_record_whose_lazy_source_is_ahead_of_its_walk_row_is_no_orphan(
    env,
) -> None:
    db, project, root = env
    record = add_network(project, rel="results/net.record")
    new = "b" * 64
    link = root / "results/net.nc"
    link.symlink_to(Path(tier_root(str(store_dir()))) / "objects" / new[:2] / new)
    # The materializer placed the new link, the walk row still names the old blob.
    save_state(root, 1, {"results/net.nc": [1, 500, 7, "a" * 64]})

    listing = scan(db, project, live=False)

    assert listing.orphans == []
    assert record in {e.path for e in listing.entries}


@pytest.mark.parametrize("fetched", [True, False], ids=["fetched", "dangling"])
def test_a_source_linked_into_the_store_is_scanned_with_its_digest(
    env, *, fetched: bool
) -> None:
    _db, project, root = env
    digest = "a" * 64
    blob = Path(tier_root(str(store_dir()))) / "objects" / digest[:2] / digest
    if fetched:
        blob.parent.mkdir(parents=True, exist_ok=True)
        blob.write_bytes(b"network")
    (root / "linked.nc").symlink_to(blob)
    save_state(root, 1, {"linked.nc": [1, 7, 7, digest]})
    (root / "plain.nc").write_bytes(b"network")

    sources = scan_networks(project).sources

    assert {s.path: s.digest for s in sources} == {
        "linked.nc": digest,
        "plain.nc": None,
    }


NOT_UTF8 = os.fsdecode(b"bad\xff")


def test_a_bad_name_lists_failed_once_and_is_never_due(env) -> None:
    db, project, root = env
    add_two_good(project)
    for name in (b"bad\xff.nc", b"bad\xfe.nc"):
        with skip_if_name_refused():
            (root / os.fsdecode(name)).write_bytes(b"CDF")
    shutil.copytree(root / "two.record", root / f"{NOT_UTF8}.record")
    (root / NOT_UTF8).mkdir()
    (root / NOT_UTF8 / "inner.nc").write_bytes(b"CDF")

    listing = scan(db, project, live=False)

    assert {(e.path, e.state, e.error) for e in listing.entries} == {
        ("one.record", "ready", None),
        ("two.record", "ready", None),
        *(
            (path, "failed", "the file name is not valid UTF-8")
            for path in ("bad\ufffd.nc", "bad\ufffd.record", "bad\ufffd/inner.nc")
        ),
    }
    assert len(listing.entries) == 5
    assert listing.sources == set()
    assert not listing.due
    ProjectNetworkListResponse(data=listing.entries).model_dump_json()


@pytest.mark.parametrize(
    ("folder", "limit"),
    [
        pytest.param("/".join(["d" * 200] * 6), "1024 characters", id="characters"),
        pytest.param("/".join(["\u7db2" * 80] * 11), "2600 bytes", id="bytes"),
    ],
)
def test_a_path_too_long_for_a_verdict_lists_failed_and_opens_no_job(
    env, folder: str, limit: str
) -> None:
    db, project, root = env
    add_two_good(project)
    with skip_if_name_refused():
        (root / folder).mkdir(parents=True)
        (root / folder / "long.nc").write_bytes(b"CDF")

    for _ in range(2):
        entries = {e.path: e for e in list_networks(db, project).data}

        assert entries["one.record"].state == entries["two.record"].state == "ready"
        long = entries[f"{folder}/long.nc"]
        assert long.state == "failed"
        assert long.error == f"the path is longer than {limit}"
        assert open_reconcile_jobs(db, project) == []


def test_a_tree_deeper_than_the_stack_is_scanned(env) -> None:
    _, project, root = env
    deep = "/".join(["a"] * 1200)
    folder = root
    with skip_if_name_refused():
        for part in deep.split("/"):
            folder /= part
            folder.mkdir()
        (folder / "deep.nc").write_bytes(b"CDF")

    assert [s.path for s in scan_networks(project).sources] == [f"{deep}/deep.nc"]


def test_an_upload_with_a_bad_name_is_dropped_as_stale(env) -> None:
    db, project, _ = env
    good = staged(project, "good.nc")
    with skip_if_name_refused():
        bad = staged(project, f"{NOT_UTF8}.nc")

    listing = scan(db, project, live=False)

    assert [e.path for e in listing.entries] == ["networks/good.nc"]
    assert [u.upload_id for u in listing.uploads] == [good]
    assert listing.stale == [bad]
