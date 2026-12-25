"""The hub's publishing site: request rows, the in-process store, one publish."""

from __future__ import annotations

import hashlib
import shutil
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import PublishPendingError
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
from pypsa_app.backend.workdir.paths import local_store, project_dir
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


def _site_adds(bkt: Bucket, project: Project, name: str, data: bytes) -> None:
    """A site's commit of ``name`` on top of the current snapshot, as version 2."""
    digest = hashlib.sha256(data).hexdigest()
    bkt.put_bytes(f"objects/{digest}", data)
    with new_session() as other:
        files = [
            SnapshotFile(path=f.path, hash=f.hash, size=f.size)
            for f in current_files(other, project.id).values()
        ]
        files.append(SnapshotFile(path=name, hash=digest, size=len(data)))
        snapshots.publish_snapshot(
            other,
            bkt,
            project.id,
            SnapshotPublish(version=2, cause="run", files=files),
        )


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


def test_a_publish_at_current_writes_the_marker(world) -> None:
    db, project, _ = world
    put_file(project, "a.txt", b"mine")
    hub.request_publish(db, project.id, cause="write")
    db.commit()

    result = hub.publish_project(project.id)

    assert (result.version, result.merged) == (1, False)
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
def test_an_undelivered_executable_retrieved_row_is_left_absent(local_world) -> None:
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
