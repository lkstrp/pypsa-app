"""The hub's publishing site: request rows, the in-process store, one publish."""

from __future__ import annotations

import contextlib
import hashlib
import shutil
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from pypsa_app.backend.database import get_engine, new_session
from pypsa_app.backend.errors import PublishPendingError, UnprocessableError
from pypsa_app.backend.models import (
    Job,
    Run,
    RunStatus,
    StorePublishRequest,
    StoreSnapshot,
)
from pypsa_app.backend.schemas.store import SnapshotFile, SnapshotPublish
from pypsa_app.backend.services.projects import publish as hub
from pypsa_app.backend.services.projects.workdir import upload_workdir_file
from pypsa_app.backend.services.store import snapshots
from pypsa_app.backend.services.store.snapshots import current_files
from pypsa_app.backend.services.store.tier import durable_tier
from pypsa_app.backend.workdir import history
from pypsa_app.backend.workdir.paths import local_store, project_dir
from runner.plugin.pypsa_app_snapshot import FileRow, Header
from tests.support.git import git
from tests.support.hubstore import hub_bucket
from tests.support.settings import settings_override
from tests.support.users import editor_access
from tests.support.workdir import add_live_run, put_file
from tests.worker.jobs.run.helpers import _backend, _queued_run

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session

    from pypsa_app.backend.bucket import Bucket
    from pypsa_app.backend.models import Project


@pytest.fixture
def world(
    store_env, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Session, Project, Bucket]]:
    db, _user, project = store_env
    yield from ((db, project, bkt) for bkt in hub_bucket(monkeypatch))


def _open_jobs(db: Session, project: Project) -> list[Job]:
    db.expire_all()
    return list(
        db.scalars(
            sa.select(Job).where(
                Job.kind == "publish",
                Job.ref_id == project.id,
                Job.done_at.is_(None),
            )
        )
    )


def test_a_request_marks_its_run_unpublished_and_opens_one_job(world) -> None:
    db, project, _ = world
    run = _queued_run(db, project, _backend(db))

    hub.request_publish(db, project.id, cause="run", run_id=run.id)
    hub.request_publish(db, project.id, cause="write")
    db.commit()

    db.refresh(run)
    assert run.published is False
    assert db.scalar(sa.select(sa.func.count(StorePublishRequest.id))) == 2
    (job,) = _open_jobs(db, project)
    assert job.group_key == f"project:{project.id}"


def test_two_requests_coalesce_into_one_version(world) -> None:
    db, project, _ = world
    run = _queued_run(db, project, _backend(db))
    put_file(project, "results/out.csv", b"a,b\n1,2\n")
    hub.request_publish(db, project.id, cause="write")
    hub.request_publish(db, project.id, cause="run", run_id=run.id)
    db.commit()

    result = hub.publish_project(project.id)

    assert (result.version, result.written) == (1, True)
    snap = snapshots.read_snapshot(db, project.id, None)
    assert snap.cause == "run"
    assert snap.run_id == run.id
    assert "results/out.csv" in current_files(db, project.id)
    db.expire_all()
    assert db.scalar(sa.select(sa.func.count(StorePublishRequest.id))) == 0
    assert db.get(Run, run.id).published is True


@contextlib.contextmanager
def _dying_spend() -> Iterator[None]:
    """Fail the spend's delete, as a job killed after its snapshot commit."""

    def die(_conn, _cursor, statement, *_rest) -> None:
        if statement.startswith("DELETE FROM store_publish_requests"):
            msg = "died before the spend"
            raise RuntimeError(msg)

    engine = get_engine()
    sa.event.listen(engine, "before_cursor_execute", die)
    try:
        with pytest.raises(RuntimeError, match="died before the spend"):
            yield
    finally:
        sa.event.remove(engine, "before_cursor_execute", die)


def _ended_run(db: Session, project: Project) -> Run:
    """A completed run of the project, its publish request pending."""
    run = _queued_run(db, project, _backend(db))
    run.status = RunStatus.COMPLETED
    hub.request_publish(db, project.id, cause="run", run_id=run.id)
    db.commit()
    return run


def _request_write(db: Session, project: Project) -> None:
    hub.request_publish(db, project.id, cause="write")
    db.commit()


def _snapshots(db: Session, project: Project) -> list[StoreSnapshot]:
    db.expire_all()
    return list(
        db.scalars(
            sa.select(StoreSnapshot)
            .where(StoreSnapshot.project_id == project.id)
            .order_by(StoreSnapshot.version)
        )
    )


def _open_requests(db: Session) -> int:
    return db.scalar(sa.select(sa.func.count(StorePublishRequest.id)))


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_a_run_and_a_later_write_publish_as_one_snapshot_of_the_run(world) -> None:
    db, project, _ = world
    put_file(project, "a.txt", b"from the run")
    run = _ended_run(db, project)
    put_file(project, "a.txt", b"edited later")
    _request_write(db, project)

    hub.publish_project(project.id)

    (snap,) = _snapshots(db, project)
    assert (snap.version, snap.run_id) == (1, run.id)
    assert current_files(db, project.id)["a.txt"].hash == _sha(b"edited later")
    assert _open_requests(db) == 0


def test_a_retried_run_publish_with_no_later_request_writes_nothing(world) -> None:
    db, project, _ = world
    put_file(project, "a.txt", b"from the run")
    run = _ended_run(db, project)
    with _dying_spend():
        hub.publish_project(project.id)
    assert _open_requests(db) == 1

    result = hub.publish_project(project.id)

    assert result.written is False
    (snap,) = _snapshots(db, project)
    assert (snap.version, snap.run_id) == (1, run.id)
    assert _open_requests(db) == 0
    assert db.get(Run, run.id).published is True
    assert hub._marker_version(project_dir(project)) == 1


def _site_adds(
    bkt: Bucket,
    project: Project,
    name: str,
    data: bytes,
    *,
    mtime_ns: int | None = None,
    mode: int | None = None,
) -> None:
    """A site's commit of ``name`` on top of the current snapshot, as the next one."""
    digest = _sha(data)
    bkt.put_bytes(f"objects/{digest}", data)
    with new_session() as other:
        version = snapshots.read_snapshot(other, project.id, None).version + 1
        files = [
            SnapshotFile(path=f.path, hash=f.hash, size=f.size)
            for f in current_files(other, project.id).values()
            if f.path != name
        ]
        files.append(
            SnapshotFile(
                path=name, hash=digest, size=len(data), mtime_ns=mtime_ns, mode=mode
            )
        )
        snapshots.publish_snapshot(
            other,
            bkt,
            project.id,
            SnapshotPublish(version=version, cause="run", files=files),
        )


def _edit_behind_a_dead_run_publish(db: Session, project: Project) -> Run:
    """Commit a run's snapshot, die before the spend, edit a file and retry."""
    put_file(project, "a.txt", b"from the run")
    run = _ended_run(db, project)
    with _dying_spend():
        hub.publish_project(project.id)
    put_file(project, "a.txt", b"edited later")
    _request_write(db, project)
    hub.publish_project(project.id)
    return run


def test_an_edit_behind_a_retried_run_publish_gets_its_own_snapshot(world) -> None:
    db, project, _ = world

    run = _edit_behind_a_dead_run_publish(db, project)

    of_run, of_edit = _snapshots(db, project)
    assert (of_run.version, of_run.run_id) == (1, run.id)
    assert (of_edit.version, of_edit.run_id) == (2, None)
    ran = snapshots.read_snapshot(db, project.id, 1)
    assert {f.path: f.hash for f in ran.files} == {"a.txt": _sha(b"from the run")}
    assert current_files(db, project.id)["a.txt"].hash == _sha(b"edited later")
    assert _open_requests(db) == 0
    assert hub._marker_version(project_dir(project)) == 2


def test_an_edit_behind_a_retried_no_change_run_publish_is_published(world) -> None:
    db, project, bkt = world
    put_file(project, "a.txt", b"first")
    _request_write(db, project)
    hub.publish_project(project.id)
    out = put_file(project, "out.txt", b"same on both sides").stat()
    _site_adds(
        bkt,
        project,
        "out.txt",
        b"same on both sides",
        mtime_ns=out.st_mtime_ns,
        mode=out.st_mode & 0o777,
    )
    run = _ended_run(db, project)
    with _dying_spend():
        hub.publish_project(project.id)
    assert [s.run_id for s in _snapshots(db, project)] == [None, None]
    assert db.get(Run, run.id).publish_conflicts == []
    put_file(project, "a.txt", b"edited later")
    _request_write(db, project)

    hub.publish_project(project.id)

    assert [s.version for s in _snapshots(db, project)] == [1, 2, 3]
    files = current_files(db, project.id)
    assert files["a.txt"].hash == _sha(b"edited later")
    assert files["out.txt"].hash == _sha(b"same on both sides")
    assert _open_requests(db) == 0
    assert hub._marker_version(project_dir(project)) == 1


def test_a_second_retry_keeps_the_marker_and_a_later_deletion(world) -> None:
    db, project, _ = world
    put_file(project, "a.txt", b"from the run")
    _ended_run(db, project)
    with _dying_spend():
        hub.publish_project(project.id)
    added = put_file(project, "b.txt", b"added later")
    _request_write(db, project)
    with _dying_spend():
        hub.publish_project(project.id)
    added.unlink()
    _request_write(db, project)

    hub.publish_project(project.id)

    assert set(current_files(db, project.id)) == {"a.txt"}
    assert hub._marker_version(project_dir(project)) == 3


def test_a_first_publish_replaces_a_higher_leftover_marker(world) -> None:
    db, project, _ = world
    put_file(project, "a.txt", b"mine")
    hub._write_marker(project_dir(project), 5)
    _request_write(db, project)

    hub.publish_project(project.id)

    assert hub._marker_version(project_dir(project)) == 1


def test_a_sync_keeps_an_edit_made_behind_a_retried_run_publish(world) -> None:
    db, project, bkt = world
    _edit_behind_a_dead_run_publish(db, project)
    _site_adds(bkt, project, "site.txt", b"from the site")

    hub.ensure_current(project.id)

    root = project_dir(project)
    assert (root / "site.txt").read_bytes() == b"from the site"
    assert (root / "a.txt").read_bytes() == b"edited later"


def test_a_publish_behind_current_merges_and_leaves_the_marker(world) -> None:
    db, project, bkt = world
    put_file(project, "a.txt", b"mine")
    hub.request_publish(db, project.id, cause="write")
    db.commit()
    hub.publish_project(project.id)
    _site_adds(bkt, project, "run.txt", b"theirs")
    put_file(project, "a.txt", b"mine, edited")
    hub.request_publish(db, project.id, cause="write")
    db.commit()

    result = hub.publish_project(project.id)

    assert (result.version, result.written, result.merged) == (3, True, True)
    files = current_files(db, project.id)
    assert sorted(files) == ["a.txt", "run.txt"]
    assert files["a.txt"].hash == hashlib.sha256(b"mine, edited").hexdigest()
    assert hub._marker_version(project_dir(project)) == 1


def test_an_unchanged_tree_publishes_nothing(world) -> None:
    db, project, _ = world
    put_file(project, "a.txt", b"same")
    hub.request_publish(db, project.id, cause="write")
    db.commit()
    first = hub.publish_project(project.id)

    again = hub.publish_project(project.id, cause="backfill")

    assert (first.version, first.written) == (1, True)
    assert (again.version, again.written) == (1, False)


def test_a_publish_stores_the_checkouts_git_facts(world) -> None:
    db, project, _ = world
    wd = project_dir(project)
    git("init", "-b", "main", cwd=wd)
    put_file(project, "a.txt", b"committed")
    git("add", "a.txt", cwd=wd)
    git("commit", "-m", "init", cwd=wd)
    put_file(project, "new.txt", b"new")
    hub.request_publish(db, project.id, cause="write")
    db.commit()

    hub.publish_project(project.id)

    snap = db.scalar(
        sa.select(StoreSnapshot).where(StoreSnapshot.project_id == project.id)
    )
    assert snap.git_sha == git("rev-parse", "HEAD", cwd=wd)
    files = current_files(db, project.id)
    assert {path: f.tracked for path, f in files.items()} == {
        "a.txt": True,
        "new.txt": False,
    }


def test_a_missing_workdir_consumes_its_requests(world) -> None:
    db, project, _ = world
    shutil.rmtree(project_dir(project))
    run = _queued_run(db, project, _backend(db))
    hub.request_publish(db, project.id, cause="run", run_id=run.id)
    db.commit()

    result = hub.publish_project(project.id)

    assert result.written is False
    db.expire_all()
    assert db.get(Run, run.id).published is True


@pytest.fixture
def local_world(store_env) -> tuple[Session, Project]:
    """The hub with no bucket: the disk tier is the durable one."""
    db, _user, project = store_env
    assert hub.bucket() is None
    return db, project


def _local_publish(db: Session, project: Project) -> int:
    hub.request_publish(db, project.id, cause="write")
    db.commit()
    result = hub.publish_project(project.id)
    assert result.version is not None
    return result.version


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_a_local_first_publish_is_version_one_and_the_tier_holds_copies(
    local_world,
) -> None:
    db, project = local_world
    path = put_file(project, "a.txt", b"alpha")

    assert _local_publish(db, project) == 1

    digest = hashlib.sha256(b"alpha").hexdigest()
    blob = local_store().local_path(digest)
    assert blob.read_bytes() == b"alpha"
    assert blob.stat().st_ino != path.stat().st_ino
    path.write_bytes(b"still writable")
    assert blob.read_bytes() == b"alpha"


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_a_local_publish_from_a_marker_carries_only_the_edit(local_world) -> None:
    db, project = local_world
    put_file(project, "a.txt", b"alpha")
    put_file(project, "b.txt", b"beta")
    assert _local_publish(db, project) == 1
    put_file(project, "a.txt", b"alpha two")

    assert _local_publish(db, project) == 2

    files = current_files(db, project.id)
    assert files["a.txt"].hash == hashlib.sha256(b"alpha two").hexdigest()
    assert files["b.txt"].hash == hashlib.sha256(b"beta").hexdigest()
    assert local_store().has(hashlib.sha256(b"alpha two").hexdigest())


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_a_registered_publish_keeps_an_absent_retrieved_row(
    registered_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _user, project = registered_env
    project.model_id = "pypsa-eur"
    db.commit()
    cutout = put_file(project, "cutouts/c.nc", b"cutout")
    put_file(project, "a.txt", b"alpha")
    assert _local_publish(db, project) == 1
    cutout.unlink()
    local_store().local_path(hashlib.sha256(b"cutout").hexdigest()).unlink()
    put_file(project, "a.txt", b"alpha two")

    assert _local_publish(db, project) == 2

    assert "cutouts/c.nc" in current_files(db, project.id)


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_a_registered_publish_records_the_commit_of_the_app_ref(
    registered_env,
) -> None:
    db, _user, project = registered_env
    wd = project_dir(project)
    git("init", "-q", "-b", "main", cwd=wd)
    put_file(project, "a.txt", b"mine")
    git("add", "a.txt", cwd=wd)
    git("commit", "-qm", "init", cwd=wd)
    pin = git("rev-parse", "HEAD", cwd=wd)
    put_file(project, "b.txt", b"added by a turn")
    commit = history.commit_paths(
        project, {"b.txt"}, author=history.ASSISTANT, subject="add b", trailers=[]
    )

    _local_publish(db, project)

    snap = db.scalar(
        sa.select(StoreSnapshot).where(StoreSnapshot.project_id == project.id)
    )
    assert snap.git_sha == commit != pin
    files = current_files(db, project.id)
    assert {path: f.tracked for path, f in files.items()} == {
        "a.txt": True,
        "b.txt": True,
    }


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_a_managed_publish_passes_a_dangling_retrieved_link(local_world) -> None:
    db, project = local_world
    settings_override(store={"lazy_min_bytes": 100})
    project.model_id = "pypsa-eur"
    db.commit()
    root = project_dir(project)
    put_file(project, "cutouts/c.nc", b"c" * 500)
    put_file(project, "a.txt", b"alpha")
    assert _local_publish(db, project) == 1
    local_store().local_path(hashlib.sha256(b"c" * 500).hexdigest()).unlink()
    shutil.rmtree(root)
    assert hub.ensure_current(project.id) is not None
    assert (root / "cutouts" / "c.nc").is_symlink()
    put_file(project, "a.txt", b"alpha two")

    assert _local_publish(db, project) == 2

    assert "cutouts/c.nc" in current_files(db, project.id)


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_an_absent_undelivered_retrieved_row_survives_the_next_publish(
    local_world,
) -> None:
    db, project = local_world
    settings_override(store={"lazy_min_bytes": 100})
    project.model_id = "pypsa-eur"
    db.commit()
    root = project_dir(project)
    body = b"#!/bin/sh\necho hi\n"
    put_file(project, "cutouts/helper.sh", body).chmod(0o755)
    assert _local_publish(db, project) == 1
    local_store().local_path(hashlib.sha256(body).hexdigest()).unlink()
    shutil.rmtree(root)
    assert hub.ensure_current(project.id) is not None
    assert not (root / "cutouts" / "helper.sh").exists()
    put_file(project, "notes.txt", b"unrelated edit")

    _local_publish(db, project)

    assert "cutouts/helper.sh" in current_files(db, project.id)


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_a_deleted_delivered_retrieved_row_leaves_the_next_publish(
    local_world,
) -> None:
    db, project = local_world
    project.model_id = "pypsa-eur"
    db.commit()
    cutout = put_file(project, "cutouts/c.nc", b"cutout")
    put_file(project, "a.txt", b"alpha")
    assert _local_publish(db, project) == 1
    cutout.unlink()

    assert _local_publish(db, project) == 2

    assert "cutouts/c.nc" not in current_files(db, project.id)


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_a_local_upload_is_refused_while_a_proposal_is_pending_then_allowed(
    local_world,
) -> None:
    db, project = local_world
    put_file(project, "a.txt", b"A")
    assert _local_publish(db, project) == 1
    run = add_live_run(db, project, RunStatus.COMPLETED)
    run.published = False
    db.commit()

    with pytest.raises(PublishPendingError):
        upload_workdir_file(db, editor_access(project), "a.txt", [b"B"])

    assert (project_dir(project) / "a.txt").read_bytes() == b"A"
    run.published = True
    db.commit()
    upload_workdir_file(db, editor_access(project), "a.txt", [b"B"])
    assert (project_dir(project) / "a.txt").read_bytes() == b"B"


def test_a_publish_of_too_many_files_is_refused_with_a_sentence(world) -> None:
    db, project, _ = world
    store = hub.HubStore(lambda: contextlib.nullcontext(db), durable_tier(), project.id)
    row = FileRow(path="a", hash="a" * 64, size=0, mtime_ns=0, mode=0o644)
    files = [row] * 100_001

    with pytest.raises(UnprocessableError, match=r"invalid snapshot files: .*100000"):
        store.publish(Header(version=None, base_version=0), files, [])


def test_a_publish_refused_as_a_whole_says_why(world) -> None:
    db, project, _ = world
    store = hub.HubStore(lambda: contextlib.nullcontext(db), durable_tier(), project.id)

    with pytest.raises(UnprocessableError, match=r"^invalid snapshot: .*base_version"):
        store.publish(Header(version=None, base_version=None), [], [])
