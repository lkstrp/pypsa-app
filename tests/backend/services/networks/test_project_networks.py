"""A project's networks are the datarecord directories its workdir holds.

Drives the listing route: files dropped into a workdir convert into records
next to them, and the listing is the only view of that.
"""

from __future__ import annotations

import os
import shutil
import uuid
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import pandas as pd
import pypsa
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from pypsa_app.backend.api.routes.project_networks import router
from pypsa_app.backend.errors import NotFoundError, UnavailableError
from pypsa_app.backend.models import (
    NetworkSourceVerdict,
    Project,
    ProjectRole,
    RunStatus,
    SourceOrigin,
    User,
    VerdictKind,
)
from pypsa_app.backend.services.networks import export, reconcile, scan
from pypsa_app.backend.services.networks.verdicts import (
    prune_verdicts,
    read_verdicts,
    set_verdict,
)
from pypsa_app.backend.workdir.conversion import convert_to_record
from pypsa_app.backend.workdir.networks import (
    delete_network_record,
    discard_orphan_record,
    discard_record,
    scan_networks,
)
from pypsa_app.backend.workdir.paths import project_dir, store_dir
from pypsa_app.backend.workdir.record import (
    RECORD_FORMAT,
    read_stamp,
)
from pypsa_app.backend.workdir.uploads import (
    place_upload_source,
    publish_upload_source,
    remove_source,
)
from tests.support.agent_monitors import add_run
from tests.support.conversion_children import stub_child
from tests.support.git import mark_checkout
from tests.support.jobs import drain_jobs
from tests.support.networks import (
    age_verdict,
    corrupt_stamp,
    cutout_stub_nc,
    listing,
    settled,
    sited_network,
    skip_unless_case_sensitive,
    unconvertible_network,
)
from tests.support.record_copies import add_record_copy, copy_record, template
from tests.support.users import add_member, add_project, add_user, authenticate_as
from tests.support.waiting import wait_for

if TYPE_CHECKING:
    from fastapi import APIRouter, FastAPI
    from sqlalchemy.orm import Session


def drained_until(check, **kwargs):
    """``wait_for`` that runs the queued conversions before each check."""

    def drained():
        drain_jobs(kinds=("reconcile", "task"))
        return check()

    return wait_for(drained, **kwargs)


def _reconverted(client, project, rel, before, message, *, origin=None) -> dict:
    """Wait until `rel` lists ready with a version other than `before`'s."""

    def newer() -> dict | None:
        entry = listing(client, project.id).get(rel)
        ok = entry and entry["state"] == "ready"
        ok = ok and (origin is None or entry["origin"] == origin)
        return entry if ok and entry["version"] != before["version"] else None

    return drained_until(newer, timeout=60, interval=0.3, message=message)


# One worker writes the record these tests read.
reads_the_sited_record = pytest.mark.xdist_group("sited_record")


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((router, "/projects"),)


@pytest.fixture
def env(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> tuple[FastAPI, Project, Path]:
    # Records here are written a moment before the sweep looks at them.
    monkeypatch.setattr(scan, "ORPHAN_GRACE_SECONDS", 0.0)
    system = db.scalar(select(User).where(User.username == "system"))
    project = add_project(db, system)
    root = project_dir(project)
    mark_checkout(root)
    return app, project, root


@pytest.fixture
def workdir() -> tuple[Project, Path]:
    """A project without a row, for what only touches its files."""
    project = Project(id=uuid.uuid4())
    root = project_dir(project)
    mark_checkout(root)
    return project, root


def tiny(name: str = "tiny", buses: int = 1) -> pypsa.Network:
    n = pypsa.Network()
    n.name = name
    n.set_snapshots(pd.date_range("2024-01-01", periods=3, freq="h"))
    for i in range(buses):
        n.add("Bus", f"b{i}")
    return n


def write_nc(network: pypsa.Network, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    network.export_to_netcdf(path)
    return path


def bump_mtime(path: Path) -> None:
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))


def _convert(
    source: Path,
    dest: Path,
    staging_root: Path,
    *,
    origin: str,
    source_path: str,
    display_name: str,
    replace: bool,
) -> None:
    convert_to_record(
        source,
        dest,
        staging_root=staging_root,
        origin=origin,
        source_path=source_path,
        run_id=None,
        display_name=display_name,
        replace=replace,
        currency=None,
    )


def test_dropped_in_file_converts_in_place(env, db: Session) -> None:
    app, project, root = env
    write_nc(tiny("study"), root / "results" / "study.nc")
    client = TestClient(app)

    first = listing(client, project.id)
    assert first["results/study.nc"]["state"] == "converting"
    # The listing only reads: the queued job converts.
    assert read_verdicts(db, project) == {}
    assert not (root / "results" / "study.record").exists()

    entry = settled(client, project.id, "results/study.record", "ready")
    assert entry["name"] == "study"
    assert entry["origin"] == "converted"
    assert entry["source_path"] == "results/study.nc"
    assert entry["version"]
    assert (root / "results" / "study.record").is_dir()
    assert "results/study.nc" not in listing(client, project.id)
    exclude = (root / ".git" / "info" / "exclude").read_text().splitlines()
    assert "*.record/" in exclude


def test_a_rewritten_source_reconverts(env) -> None:
    app, project, root = env
    source = root / "study.nc"
    write_nc(tiny(), source)
    client = TestClient(app)
    before = settled(client, project.id, "study.record", "ready")

    write_nc(tiny(buses=3), source)
    bump_mtime(source)
    assert listing(client, project.id)["study.record"]["state"] == "converting"
    _reconverted(
        client, project, "study.record", before, "record never followed source"
    )


def test_a_failed_conversion_is_not_retried_until_the_file_changes(
    env, db, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, project, root = env
    queued: list[str] = []
    real = reconcile.convert_to_record

    def spy(source, *args, **kwargs):
        queued.append(kwargs["source_path"])
        return real(source, *args, **kwargs)

    monkeypatch.setattr(reconcile, "convert_to_record", spy)
    source = root / "bad.nc"
    write_nc(unconvertible_network(), source)
    client = TestClient(app)

    failed = settled(client, project.id, "bad.nc", "failed")
    assert "labels claimed by more than one category" in failed["error"]
    settled_count = len(queued)
    for _ in range(3):
        assert listing(client, project.id)["bad.nc"]["state"] == "failed"
    assert len(queued) == settled_count

    bump_mtime(source)
    assert listing(client, project.id)["bad.nc"]["state"] == "converting"
    assert len(queued) == settled_count
    drain_jobs(kinds=("reconcile",))
    assert len(queued) == settled_count + 1


def test_two_sources_for_one_record_list_one_as_failed(env) -> None:
    app, project, root = env
    skip_unless_case_sensitive(root)
    n = tiny()
    write_nc(n, root / "net.nc")
    write_nc(n, root / "net.NC")
    client = TestClient(app)

    settled(client, project.id, "net.record", "ready")

    # net.NC sorts first, so it is the one converted.
    assert read_stamp(root / "net.record").source_path == "net.NC"
    conflict = listing(client, project.id)["net.nc"]
    assert conflict["state"] == "failed"
    assert conflict["error"] == "another network file already converts to net.record"


def test_losing_a_publish_race_keeps_the_winners_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = write_nc(tiny(), tmp_path / "study.nc")
    dest = tmp_path / "study.record"
    real_rename = Path.rename

    def racing(self: Path, target: Path) -> Path:
        if self.parent.name == "staging" and not self.name.endswith(".old"):
            dest.mkdir()
            (dest / "winner").write_text("won")
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", racing)
    _convert(
        source,
        dest,
        tmp_path / "staging",
        origin="converted",
        source_path="study.nc",
        display_name="study.nc",
        replace=True,
    )

    assert (dest / "winner").read_text() == "won"


def _convert_raising(
    monkeypatch: pytest.MonkeyPatch, exc: Exception | None, clock: list[float]
) -> None:
    real = reconcile.convert_to_record
    calls = {"n": 0}

    def convert(*args, **kwargs):
        calls["n"] += 1
        if exc is not None and (calls["n"] == 1 or clock[0] < 0):
            raise exc
        return real(*args, **kwargs)

    monkeypatch.setattr(reconcile, "convert_to_record", convert)


def test_losing_the_aside_step_of_a_publish_race_keeps_the_winners_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = write_nc(tiny(), tmp_path / "study.nc")
    dest = tmp_path / "study.record"
    dest.mkdir()
    (dest / "old").write_text("old")
    real_rename = Path.rename

    def racing(self: Path, target: Path) -> Path:
        if self == dest:
            shutil.rmtree(dest)
            dest.mkdir()
            (dest / "winner").write_text("won")
            raise FileNotFoundError(dest)
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", racing)
    _convert(
        source,
        dest,
        tmp_path / "staging",
        origin="converted",
        source_path="study.nc",
        display_name="study.nc",
        replace=True,
    )

    assert (dest / "winner").read_text() == "won"


# --- the path-keyed read surface ---------------------------------------------


def url(project: Project, route: str = "") -> str:
    suffix = f"/{route}" if route else ""
    return f"/projects/{project.id}/networks{suffix}"


def add_upload(project: Project, rel: str, network: pypsa.Network) -> str:
    """An upload as the app keeps it: `rel` and its source `.nc` side by side."""
    root = project_dir(project)
    source_rel = str(PurePosixPath(rel).with_suffix(".nc"))
    source = write_nc(network, root / source_rel)
    _convert(
        source,
        root / rel,
        root / ".pypsa-app" / "staging",
        origin="upload",
        source_path=source_rel,
        display_name=f"{network.name}.nc",
        replace=False,
    )
    return rel


@reads_the_sited_record
def test_a_record_opens_through_detail_components_and_map(env) -> None:
    app, project, _root = env
    rel = add_record_copy(project, "results/grid.record", sited_network)
    client = TestClient(app)

    detail = client.get(url(project, "detail"), params={"path": rel})
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["path"] == rel
    assert body["state"] == "ready"
    assert body["name"] == "grid"
    assert body["effective_role"] == "owner"
    assert body["components_count"]["Bus"] == 5
    assert body["dimensions"]["timesteps"]["count"] == 2

    comp = client.get(url(project, "components/Generator"), params={"path": rel})
    assert comp.status_code == 200, comp.text
    assert set(comp.json()["index"]) == {"wind1", "solarX"}

    geo = client.get(url(project, "map"), params={"path": rel})
    assert geo.status_code == 200, geo.text
    assert "AC" in geo.json()["carriers"]


READS: dict[str, dict[str, str]] = {
    "detail": {},
    "catalogue": {},
    "components/Bus": {},
    "export": {},
    "map": {},
    "map/snapshots": {},
    "map/sources": {},
    "map/values": {"target": "bus", "source": "a:Bus.v_nom"},
}
NO_RECORDS = (
    "../outside.record",
    "/etc",
    ".pypsa-app/hidden.record",
    "missing.record",
    "results",
)


@reads_the_sited_record
def test_no_read_serves_a_path_that_is_no_visible_record(env) -> None:
    app, project, root = env
    add_record_copy(project, "results/grid.record", sited_network)
    copy_record(sited_network, root / ".pypsa-app" / "hidden.record")
    copy_record(sited_network, root.parent / "outside.record")
    client = TestClient(app)

    served = {
        (route, path): res.status_code
        for route, params in READS.items()
        for path in NO_RECORDS
        if (
            res := client.get(url(project, route), params={"path": path, **params})
        ).status_code
        != 404
    }

    assert served == {}
    gone = client.get(url(project, "detail"), params={"path": "missing.record"})
    assert gone.json()["detail"] == "Network not found"
    for route, params in READS.items():
        ok = client.get(
            url(project, route), params={"path": "results/grid.record", **params}
        )
        assert ok.status_code == 200, (route, ok.text)


@reads_the_sited_record
def test_a_non_member_gets_404(env, db: Session) -> None:
    app, project, _root = env
    rel = add_record_copy(project, "grid.record", sited_network)
    authenticate_as(app, add_user(db))

    res = TestClient(app).get(url(project, "detail"), params={"path": rel})

    assert res.status_code == 404, res.text


def test_a_viewer_reads_but_cannot_delete(env, db: Session) -> None:
    app, project, _root = env
    rel = add_upload(project, "networks/up.record", tiny("up"))
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)
    client = TestClient(app)

    assert client.get(url(project, "detail"), params={"path": rel}).status_code == 200
    res = client.delete(url(project), params={"path": rel})

    assert res.status_code == 403, res.text


def test_deleting_an_upload_removes_its_record_and_source(env) -> None:
    app, project, root = env
    rel = add_upload(project, "networks/up.record", tiny("up"))
    assert (root / "networks" / "up.nc").is_file()
    client = TestClient(app)

    res = client.delete(url(project), params={"path": rel})

    assert res.status_code == 200, res.text
    assert not (root / rel).exists()
    assert not (root / "networks" / "up.nc").exists()
    assert rel not in listing(client, project.id)


def test_deleting_during_a_live_run_is_409_and_changes_nothing(
    env, db: Session
) -> None:
    app, project, root = env
    rel = add_upload(project, "networks/up.record", tiny("up"))
    add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)

    res = TestClient(app).delete(url(project), params={"path": rel})

    assert res.status_code == 409, res.text
    assert res.json()["code"] == "run_in_progress"
    assert (root / rel).is_dir()
    assert (root / "networks" / "up.nc").is_file()


def _other_records(root: Path) -> Path:
    """A `networks` folder of another project, holding what `root`'s one holds."""
    other = Project(id=uuid.uuid4())
    add_upload(other, "networks/up.record", tiny("theirs"))
    return project_dir(other) / "networks"


def _before(monkeypatch: pytest.MonkeyPatch, module: object, name: str, swap) -> None:
    """Run `swap` once, just before the first call of `module.name`."""
    real = getattr(module, name)
    pending = [swap]

    def patched(*args, **kwargs):
        if pending:
            pending.pop()()
        return real(*args, **kwargs)

    monkeypatch.setattr(module, name, patched)


def _link_away(path: Path, target: Path, aside: Path) -> None:
    path.rename(aside)
    path.symlink_to(target)


def test_a_folder_swapped_for_a_link_keeps_the_other_projects_record(
    workdir, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, root = workdir
    add_upload(project, "networks/up.record", tiny("up"))
    theirs = _other_records(root)
    _before(
        monkeypatch,
        uuid,
        "uuid4",
        lambda: _link_away(root / "networks", theirs, tmp_path / "aside"),
    )

    with pytest.raises(NotFoundError):
        delete_network_record(project, "networks/up.record")

    assert sorted(p.name for p in theirs.iterdir()) == ["up.nc", "up.record"]


def test_a_record_swapped_for_a_link_is_unlinked_not_followed(
    workdir, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, root = workdir
    add_upload(project, "networks/up.record", tiny("up"))
    theirs = _other_records(root) / "up.record"
    _before(
        monkeypatch,
        uuid,
        "uuid4",
        lambda: _link_away(root / "networks/up.record", theirs, tmp_path / "aside"),
    )

    delete_network_record(project, "networks/up.record")

    assert any(theirs.iterdir())
    assert [p.name for p in (root / "networks").iterdir()] == ["up.nc"]


def test_deleting_a_record_outside_the_project_is_not_found(workdir) -> None:
    project, root = workdir
    stored = store_dir() / uuid.uuid4().hex
    add_upload(project, "networks/up.record", tiny("up"))
    stored.parent.mkdir(parents=True, exist_ok=True)
    (root / "networks/up.record").rename(stored)
    (root / "networks/up.record").symlink_to(stored)

    with pytest.raises(NotFoundError):
        delete_network_record(project, "networks/up.record")
    discard_record(project, "networks/up.nc")

    assert any(stored.iterdir())


def test_discarding_through_a_swapped_folder_keeps_the_other_projects_record(
    workdir, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, root = workdir
    add_upload(project, "networks/up.record", tiny("up"))
    theirs = _other_records(root)
    _before(
        monkeypatch,
        shutil,
        "rmtree",
        lambda: _link_away(root / "networks", theirs, tmp_path / "aside"),
    )

    discard_record(project, "networks/up.nc")

    assert (theirs / "up.record").is_dir()
    assert not (tmp_path / "aside" / "up.record").exists()


def test_removing_a_source_through_a_swapped_folder_keeps_the_other_projects_file(
    workdir, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, root = workdir
    add_upload(project, "networks/up.record", tiny("up"))
    theirs = _other_records(root)
    _before(
        monkeypatch,
        os,
        "unlink",
        lambda: _link_away(root / "networks", theirs, tmp_path / "aside"),
    )

    remove_source(project, "networks/up.nc")

    assert (theirs / "up.nc").is_file()
    assert not (tmp_path / "aside" / "up.nc").exists()


def test_deleting_a_linked_source_keeps_the_blob(workdir) -> None:
    project, root = workdir
    blob = store_dir() / uuid.uuid4().hex
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(b"shared")
    (root / "networks").mkdir(parents=True)
    (root / "networks/up.nc").symlink_to(blob)

    remove_source(project, "networks/up.nc")

    assert not os.path.lexists(root / "networks/up.nc")
    assert blob.read_bytes() == b"shared"


def test_removing_a_source_already_gone_is_fine(workdir) -> None:
    project, _root = workdir

    remove_source(project, "networks/gone.nc")


def test_touching_an_uploaded_source_reconverts_it_and_keeps_it_deletable(env) -> None:
    app, project, root = env
    rel = add_upload(project, "networks/up.record", tiny("up"))
    client = TestClient(app)
    before = settled(client, project.id, rel, "ready")
    assert before["origin"] == "upload"

    bump_mtime(root / "networks" / "up.nc")
    assert listing(client, project.id)[rel]["state"] == "converting"
    entry = _reconverted(client, project, rel, before, "upload never reconverted")
    assert entry["origin"] == "upload"
    assert client.delete(url(project), params={"path": rel}).status_code == 200
    assert not (root / "networks" / "up.nc").exists()


def test_a_placed_upload_source_is_invisible_until_published(env) -> None:
    app, project, root = env
    staged = write_nc(tiny("up"), root / ".pypsa-app" / "uploads" / "x" / "up.nc")
    client = TestClient(app)

    placed = place_upload_source(project, staged, "networks/up.nc", link=True)

    assert placed.is_file()
    assert scan_networks(project).sources == []
    # Only the staged file's own "converting" entry shows, not the placed copy.
    entries = listing(client, project.id)
    assert {path: e["state"] for path, e in entries.items()} == {
        "networks/up.nc": "converting"
    }
    assert not (root / "networks" / "up.nc").exists()

    publish_upload_source(project, placed, "networks/up.nc", "networks/up.record")

    assert not placed.exists()
    assert [s.path for s in scan_networks(project).sources] == ["networks/up.nc"]


def test_an_outdated_or_invalid_stamp_reconverts_instead_of_listing_as_workflow(
    env,
) -> None:
    app, project, root = env
    write_nc(tiny(), root / "study.nc")
    client = TestClient(app)
    before = settled(client, project.id, "study.record", "ready")

    corrupt_stamp(root / "study.record", {"unexpected": True})

    _reconverted(
        client,
        project,
        "study.record",
        before,
        "stamp never replaced",
        origin="converted",
    )
    stamp = read_stamp(root / "study.record")
    assert stamp is not None
    assert stamp.format == RECORD_FORMAT


def test_deleting_a_converted_record_is_409(env) -> None:
    app, project, root = env
    write_nc(tiny("study"), root / "study.nc")
    client = TestClient(app)
    settled(client, project.id, "study.record", "ready")

    res = client.delete(url(project), params={"path": "study.record"})

    assert res.status_code == 409, res.text
    assert (root / "study.record").is_dir()


@reads_the_sited_record
def test_deleting_a_workflow_record_is_409(env) -> None:
    app, project, root = env
    rel = add_record_copy(project, "results/grid.record", sited_network)

    res = TestClient(app).delete(url(project), params={"path": rel})

    assert res.status_code == 409, res.text
    assert (root / rel).is_dir()


def test_deleting_a_missing_record_is_404(env) -> None:
    app, project, _root = env

    res = TestClient(app).delete(url(project), params={"path": "nope.record"})

    assert res.status_code == 404, res.text


def _upload_record(project: Project, root: Path) -> str:
    """A published upload record with its source beside it, as an upload leaves them."""
    source = write_nc(tiny("up"), root / "networks" / "up.nc")
    _convert(
        source,
        root / "networks" / "up.record",
        root / ".pypsa-app" / "staging",
        origin="upload",
        source_path="networks/up.nc",
        display_name="up.nc",
        replace=False,
    )
    return "networks/up.nc"


def test_a_transient_failure_keeps_an_upload_an_upload_across_the_retry(
    env, db, monkeypatch: pytest.MonkeyPatch
) -> None:
    _app, project, root = env
    source_rel = _upload_record(project, root)
    bump_mtime(root / source_rel)
    _convert_raising(monkeypatch, OSError(28, "No space left on device"), [1.0])

    reconcile.reconcile(project)

    assert not (root / "networks" / "up.record").exists()
    assert read_verdicts(db, project)[source_rel].origin is SourceOrigin.UPLOAD
    age_verdict(db, project, source_rel)
    reconcile.reconcile(project)
    stamp = read_stamp(root / "networks" / "up.record")
    assert stamp is not None
    assert stamp.origin == "upload"


def test_a_fresh_record_is_not_swept_as_an_orphan(
    env, db, monkeypatch: pytest.MonkeyPatch
) -> None:
    _app, project, root = env
    monkeypatch.setattr(scan, "ORPHAN_GRACE_SECONDS", 60.0)
    source_rel = _upload_record(project, root)
    (root / source_rel).unlink()

    assert scan.scan(db, project, live=False).orphans == []

    monkeypatch.setattr(scan, "ORPHAN_GRACE_SECONDS", 0.0)
    assert scan.scan(db, project, live=False).orphans == ["networks/up.record"]


def test_discarding_an_orphan_keeps_a_record_whose_source_reappeared(workdir) -> None:
    project, root = workdir
    source_rel = _upload_record(project, root)

    discard_orphan_record(project, "networks/up.record")

    assert (root / source_rel).is_file()
    assert (root / "networks" / "up.record").is_dir()
    (root / source_rel).unlink()
    discard_orphan_record(project, "networks/up.record")
    assert not (root / "networks" / "up.record").exists()


def test_a_failing_orphan_removal_is_logged_not_raised(
    workdir, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    project, root = workdir
    source_rel = _upload_record(project, root)
    (root / source_rel).unlink()

    def deny(*_args, **_kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(shutil, "rmtree", deny)

    discard_orphan_record(project, "networks/up.record")

    assert "Orphan record could not be removed" in caplog.text


def test_publishing_never_overwrites_a_file_that_appeared_meanwhile(workdir) -> None:
    project, root = workdir
    staged = write_nc(tiny("up"), root / ".pypsa-app" / "uploads" / "x" / "up.nc")
    placed = place_upload_source(project, staged, "networks/up.nc", link=True)
    record = root / "networks" / "up.record"
    _convert(
        placed,
        record,
        root / ".pypsa-app" / "staging",
        origin="upload",
        source_path="networks/up.nc",
        display_name="up.nc",
        replace=False,
    )
    (root / "networks" / "up.nc").write_bytes(b"theirs")

    with pytest.raises(FileExistsError):
        publish_upload_source(project, placed, "networks/up.nc", "networks/up.record")

    assert (root / "networks" / "up.nc").read_bytes() == b"theirs"
    assert not placed.exists()
    assert not record.exists()


def test_a_failed_publish_takes_the_placed_source_and_record_with_it(
    workdir, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, root = workdir
    source = write_nc(tiny("up"), root / "networks" / ".hidden-up.nc")
    _convert(
        source,
        root / "networks" / "up.record",
        root / ".pypsa-app" / "staging",
        origin="upload",
        source_path="networks/up.nc",
        display_name="up.nc",
        replace=False,
    )

    def boom(*_args, **_kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(os, "link", boom)

    with pytest.raises(PermissionError):
        publish_upload_source(project, source, "networks/up.nc", "networks/up.record")

    assert not source.exists()
    assert not (root / "networks" / "up.record").exists()


def test_the_kernel_passes_on_that_the_child_was_unavailable(workdir) -> None:
    _project, root = workdir
    source = write_nc(tiny(), root / "study.nc")

    with pytest.raises(UnavailableError):
        convert_to_record(
            source,
            root / "study.record",
            staging_root=root / ".pypsa-app" / "staging",
            origin="converted",
            source_path="study.nc",
            run_id=None,
            display_name="study.nc",
            replace=True,
            currency=None,
            command=stub_child("unavailable"),
        )
    assert not (root / "study.record").exists()
    assert list((root / ".pypsa-app" / "staging").iterdir()) == []


def test_the_kernel_refuses_an_existing_dest_without_replace(workdir) -> None:
    _project, root = workdir
    source = write_nc(tiny(), root / "study.nc")
    (root / "study.record").mkdir()

    with pytest.raises(FileExistsError):
        _convert(
            source,
            root / "study.record",
            root / ".pypsa-app" / "staging",
            origin="upload",
            source_path="study.nc",
            display_name="study.nc",
            replace=False,
        )


def test_a_record_is_current_right_after_an_upload_publishes(env, db) -> None:
    _app, project, root = env
    _upload_record(project, root)

    listed = scan.scan(db, project, live=False)

    assert listed.due_sources == []
    assert [e.state for e in listed.entries] == ["ready"]


@reads_the_sited_record
def test_export_response_leaves_no_temp_file_when_the_write_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    scratch = tmp_path / "scratch"

    def boom(self: pypsa.Network, *_args: object, **_kwargs: object) -> None:
        msg = "disk full"
        raise RuntimeError(msg)

    monkeypatch.setattr(pypsa.Network, "export_to_netcdf", boom)

    with pytest.raises(RuntimeError, match="disk full"):
        export.export_response(
            template(sited_network)[1],
            "results/grid.record",
            scratch_dir=scratch,
        )

    assert not list(scratch.iterdir())


@reads_the_sited_record
def test_export_response_leaves_no_temp_file_when_the_response_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    scratch = tmp_path / "scratch"

    def boom(*_args: object, **_kwargs: object) -> None:
        msg = "no response"
        raise RuntimeError(msg)

    monkeypatch.setattr(export, "FileResponse", boom)

    with pytest.raises(RuntimeError, match="no response"):
        export.export_response(
            template(sited_network)[1],
            "results/grid.record",
            scratch_dir=scratch,
        )

    assert not list(scratch.iterdir())


def _verdict_count(db: Session, project: Project) -> int:
    return len(read_verdicts(db, project))


def test_a_changed_stat_is_judged_again(env, db) -> None:
    _app, project, root = env
    cutout_stub_nc(root / "cutout.nc")
    reconcile.reconcile(project)
    old = read_verdicts(db, project)["cutout.nc"]
    assert old.kind is VerdictKind.NOT_NETWORK

    bump_mtime(root / "cutout.nc")
    reconcile.reconcile(project)

    new = read_verdicts(db, project)["cutout.nc"]
    assert new.kind is VerdictKind.NOT_NETWORK
    assert new.mtime_ns != old.mtime_ns
    assert _verdict_count(db, project) == 1


def test_pruning_keeps_only_the_named_sources(engine_db: Session) -> None:
    project = add_project(engine_db, add_user(engine_db))
    for path in ("a.nc", "b.nc"):
        set_verdict(
            engine_db,
            project,
            path,
            NetworkSourceVerdict(size=1, mtime_ns=1, kind=VerdictKind.NOT_NETWORK),
        )

    prune_verdicts(engine_db, project, {"a.nc"})
    assert set(read_verdicts(engine_db, project)) == {"a.nc"}

    prune_verdicts(engine_db, project, set())
    assert read_verdicts(engine_db, project) == {}


def test_a_refused_conditional_write_leaves_the_stored_row(
    engine_db: Session,
) -> None:
    project = add_project(engine_db, add_user(engine_db))
    set_verdict(
        engine_db,
        project,
        "a.nc",
        NetworkSourceVerdict(size=1, mtime_ns=1, kind=VerdictKind.FAILED, attempts=1),
    )

    set_verdict(
        engine_db,
        project,
        "a.nc",
        NetworkSourceVerdict(size=1, mtime_ns=1, kind=VerdictKind.FAILED, attempts=2),
        only_if=lambda stored: stored is None,
    )

    assert read_verdicts(engine_db, project)["a.nc"].attempts == 1
