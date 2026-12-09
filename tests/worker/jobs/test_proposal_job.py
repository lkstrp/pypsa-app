"""The `proposal` job: a run's undelivered proposal, retried until it lands."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from pypsa_app.backend.jobs import Outcome
from pypsa_app.backend.models import Project, Run
from pypsa_app.backend.services.projects import publish as hub
from pypsa_app.backend.services.store.snapshots import current_files
from pypsa_app.backend.workdir.paths import local_store, project_dir
from pypsa_app.worker.jobs import proposal as job
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend
from tests.support.hubstore import hub_bucket
from tests.support.workdir import put_file
from tests.worker.jobs.run.helpers import _backend, _queued_run

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session

    from pypsa_app.backend.bucket import Bucket


@pytest.fixture
def world(
    store_env, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Session, Project, Bucket]]:
    db, _user, project = store_env
    yield from ((db, project, b) for b in hub_bucket(monkeypatch))


def _unpublished(db: Session, project: Project, state: object):
    fake = install_fake_backend(FakeComputeBackend(shares_storage=False))
    fake.proposal_state = state  # type: ignore[assignment]
    run = _queued_run(db, project, _backend(db))
    run.published = False
    db.commit()
    return fake, run


def test_the_job_settles_once_the_backend_reports_delivered(
    world,
) -> None:
    db, project, _bkt = world
    fake, run = _unpublished(db, project, "pending")

    assert job.entry(run.id) == Outcome.FAILED

    fake.proposal_state = "delivered"
    assert job.entry(run.id) == Outcome.SETTLED
    assert [p[0] for p in fake.proposals] == [str(run.id)] * 2


def test_an_error_fails_the_job_for_the_workers_backoff(world) -> None:
    db, project, _bkt = world
    _fake, run = _unpublished(db, project, RuntimeError("ssh down"))

    assert job.entry(run.id) == Outcome.FAILED


def test_none_clears_the_flag(world) -> None:
    db, project, _bkt = world
    _fake, run = _unpublished(db, project, "none")

    assert job.entry(run.id) == Outcome.SETTLED

    db.expire_all()
    assert db.get(Run, run.id).published is None


def test_a_published_run_is_settled_without_delivery(world) -> None:
    db, project, _bkt = world
    fake, run = _unpublished(db, project, "delivered")
    run.published = True
    db.commit()

    assert job.entry(run.id) == Outcome.SETTLED
    assert fake.proposals == []


def test_settle_run_version_brings_the_workdir_to_the_new_version(world) -> None:
    db, project, _bkt = world
    put_file(project, "a.txt", b"a")
    hub.publish_project(project.id)
    put_file(project, "results/out.csv", b"1\n")
    hub.publish_project(project.id)
    workdir = project_dir(project)
    (workdir / "results/out.csv").unlink()
    hub._write_marker(workdir, 1)
    run = _queued_run(db, project, _backend(db))

    hub.settle_run_version(run.id)

    assert (workdir / "results/out.csv").read_bytes() == b"1\n"
    assert hub._marker_version(workdir) == 2


def _pulled(db: Session, project: Project, *, mark_fails: bool = False):
    """A run whose cluster holds a one-file proposal, its blob in the hub tier."""
    from runner.plugin.pypsa_app_snapshot.walk import tier_object
    from tests.support.fakes.compute import FakePullMirror

    data = b"1,2\n"
    digest = hashlib.sha256(data).hexdigest()
    blob = tier_object(local_store().root, digest)
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(data)
    fake = install_fake_backend(FakeComputeBackend(shares_storage=False))
    run = _queued_run(db, project, _backend(db))
    run.published = False
    db.commit()
    fake.pull_mirror = FakePullMirror(
        {
            "project_id": str(project.id),
            "run_id": str(run.id),
            "base_version": 0,
            "bundle_hash": None,
            "refs_digest": "a" * 64,
            "origin_url": None,
            "pinned_ref": None,
            "files": [
                {
                    "path": "results/out.csv",
                    "hash": digest,
                    "size": len(data),
                    "mtime_ns": None,
                    "mode": None,
                }
            ],
            "blobs": [{"hash": digest, "size": len(data)}],
        },
        mark_fails=mark_fails,
    )
    return fake, run


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_a_pulled_proposal_commits_once_and_the_run_is_published(
    store_env,
) -> None:
    db, _user, project = store_env
    fake, run = _pulled(db, project)

    assert job.entry(run.id) == Outcome.SETTLED

    db.expire_all()
    assert db.get(Run, run.id).published is True
    assert "results/out.csv" in current_files(db, project.id)
    assert fake.pull_mirror.delivered


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_a_second_delivery_commits_nothing_new(store_env) -> None:
    db, _user, project = store_env
    fake, run = _pulled(db, project)
    assert job.entry(run.id) == Outcome.SETTLED
    version = db.scalar(
        sa.select(Project.snapshot_version).where(Project.id == project.id)
    )
    db.expire_all()
    db.get(Run, run.id).published = False
    db.commit()
    fake.pull_mirror.delivered = False

    assert job.entry(run.id) == Outcome.SETTLED

    db.expire_all()
    assert db.get(Project, project.id).snapshot_version == version
    assert db.get(Run, run.id).published is True


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
async def test_a_failed_marking_answers_delivered_and_a_replay_commits_nothing(
    store_env,
) -> None:
    db, _user, project = store_env
    fake, run = _pulled(db, project, mark_fails=True)
    workdir = str(project_dir(project))

    assert await fake.deliver_proposal(str(run.id), workdir) == "delivered"
    assert not fake.pull_mirror.delivered
    version = db.scalar(
        sa.select(Project.snapshot_version).where(Project.id == project.id)
    )

    fake.pull_mirror.mark_fails = False
    assert await fake.deliver_proposal(str(run.id), workdir) == "delivered"
    assert fake.pull_mirror.delivered
    db.expire_all()
    assert db.get(Project, project.id).snapshot_version == version


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_a_failed_marking_still_settles_the_waiting_run(store_env) -> None:
    db, _user, project = store_env
    fake, run = _pulled(db, project, mark_fails=True)

    assert job.entry(run.id) == Outcome.SETTLED

    db.expire_all()
    assert db.get(Run, run.id).published is True
    assert not fake.pull_mirror.delivered
    assert "results/out.csv" in current_files(db, project.id)
    assert (
        hub._marker_version(project_dir(project))
        == db.get(Project, project.id).snapshot_version
    )
