"""The `proposal` job: a run's undelivered proposal, retried until it lands."""

from __future__ import annotations

import hashlib
import uuid
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from pypsa_app.backend.jobs import queue
from pypsa_app.backend.jobs.queue import TASK_ATTEMPTS_CAP, Outcome
from pypsa_app.backend.models import Job, Project, Run, RunStatus, StudyRun
from pypsa_app.backend.services.networks.reconcile import settle_run_version
from pypsa_app.backend.services.projects import publish as hub
from pypsa_app.backend.services.store.snapshots import current_files
from pypsa_app.backend.workdir.paths import local_store, project_dir
from pypsa_app.worker.jobs import proposal as job
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend
from tests.support.hubstore import hub_bucket
from tests.support.study import study_of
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


def _unpublished(db: Session, project: Project, state: object, **kwargs: object):
    fake = install_fake_backend(FakeComputeBackend(shares_storage=False))
    fake.proposal_state = state  # type: ignore[assignment]
    run = _queued_run(db, project, _backend(db), **kwargs)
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


def _open_settles(db: Session, run: Run) -> int:
    db.expire_all()
    return db.scalar(
        sa.select(sa.func.count(Job.id)).where(
            Job.kind == "settle", Job.ref_id == run.id, Job.done_at.is_(None)
        )
    )


@pytest.mark.parametrize("state", ["delivered", "none"])
def test_closing_the_job_queues_the_deferred_study_settlement(
    world, state: str
) -> None:
    db, project, _bkt = world
    fake, run = _unpublished(db, project, "pending", study_id=study_of(db, project).id)

    assert job.entry(run.id) == Outcome.FAILED
    assert _open_settles(db, run) == 0

    fake.proposal_state = state  # type: ignore[assignment]
    assert job.entry(run.id) == Outcome.SETTLED
    assert _open_settles(db, run) == 1


def test_a_run_without_a_study_queues_no_settlement(world) -> None:
    db, project, _bkt = world
    _fake, run = _unpublished(db, project, "delivered")

    assert job.entry(run.id) == Outcome.SETTLED
    assert _open_settles(db, run) == 0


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

    settle_run_version(run.id)

    assert (workdir / "results/out.csv").read_bytes() == b"1\n"
    assert hub._marker_version(workdir) == 2


def _open_proposal(db: Session, run: Run, attempts: int) -> None:
    queue.enqueue(db, "proposal", run.id, group_key=f"project:{run.project_id}")
    db.flush()
    db.execute(
        sa.update(Job)
        .where(Job.kind == "proposal", Job.ref_id == run.id)
        .values(attempts=attempts)
    )
    db.commit()


def _verdict(db: Session, run: Run) -> StudyRun | None:
    db.expire_all()
    return db.get(StudyRun, run.id)


@pytest.mark.parametrize("state", ["pending", RuntimeError("ssh down")])
def test_a_proposal_past_the_cap_settles_the_study_as_infra_error(
    world, state: object
) -> None:
    db, project, _bkt = world
    fake, run = _unpublished(db, project, state, study_id=study_of(db, project).id)
    _open_proposal(db, run, TASK_ATTEMPTS_CAP + 1)

    assert job.entry(run.id) == Outcome.FAILED

    row = _verdict(db, run)
    assert row is not None
    assert row.verdict == "infra-error"
    assert [f["code"] for f in row.findings] == ["proposal-undelivered"]
    assert _open_settles(db, run) == 0

    # Delivery keeps retrying, and a late landing re-settles the study.
    fake.proposal_state = "delivered"
    assert job.entry(run.id) == Outcome.SETTLED
    assert _open_settles(db, run) == 1


def test_past_the_cap_the_verdict_is_written_before_delivery(world) -> None:
    db, project, _bkt = world
    fake, run = _unpublished(db, project, "pending", study_id=study_of(db, project).id)
    _open_proposal(db, run, TASK_ATTEMPTS_CAP + 1)

    def crash() -> None:
        raise SystemExit(1)

    fake.on_proposal = crash
    with pytest.raises(SystemExit):
        job.entry(run.id)

    row = _verdict(db, run)
    assert row is not None
    assert row.verdict == "infra-error"


def test_a_delivered_proposal_whose_sync_is_held_gets_no_undelivered_verdict(
    world,
) -> None:
    db, project, _bkt = world
    _fake, run, _other, _workdir = _held_by_a_queued_run(
        db, project, study_id=study_of(db, project).id
    )
    run.published = True
    db.commit()
    _open_proposal(db, run, TASK_ATTEMPTS_CAP + 1)

    assert job.entry(run.id) == Outcome.FAILED
    row = _verdict(db, run)
    assert row is None or row.verdict is None


def test_a_proposal_under_the_cap_leaves_the_study_unsettled(world) -> None:
    db, project, _bkt = world
    _fake, run = _unpublished(db, project, "pending", study_id=study_of(db, project).id)
    _open_proposal(db, run, TASK_ATTEMPTS_CAP)

    assert job.entry(run.id) == Outcome.FAILED
    row = _verdict(db, run)
    assert row is None or row.verdict is None


def test_a_backendless_run_closes_the_job_and_queues_the_settlement(world) -> None:
    db, project, _bkt = world
    fake, run = _unpublished(db, project, "pending", study_id=study_of(db, project).id)
    run.backend_id = None
    db.commit()

    assert job.entry(run.id) == Outcome.SETTLED
    assert fake.proposals == []
    assert _open_settles(db, run) == 1
    db.expire_all()
    assert db.get(Run, run.id).published is None


def _behind_a_queued_run(db: Session, project: Project, **kwargs: object):
    """A completed run with a delivered proposal whose snapshot v2 the workdir, still
    at v1, has not taken, and another run queued on the project, its job unclaimed."""
    put_file(project, "a.txt", b"a")
    hub.publish_project(project.id)
    put_file(project, "results/out.csv", b"1\n")
    hub.publish_project(project.id)
    workdir = project_dir(project)
    (workdir / "results/out.csv").unlink()
    hub._write_marker(workdir, 1)
    fake, run = _unpublished(db, project, "delivered", **kwargs)
    run.status = RunStatus.COMPLETED
    queue.mark_done(db, "run", run.id)
    db.commit()
    other = _queued_run(db, project, _backend(db))
    return fake, run, other, workdir


def _held_by_a_queued_run(db: Session, project: Project, **kwargs: object):
    """As `_behind_a_queued_run`, the queued run's job claimed, so it holds the sync."""
    fake, run, other, workdir = _behind_a_queued_run(db, project, **kwargs)
    claimed = queue.claim_job(db, kinds=["run"], claimed_by=uuid.uuid4())
    assert claimed is not None
    assert claimed.ref_id == other.id
    return fake, run, other, workdir


def test_a_sync_held_by_a_queued_run_keeps_the_job_open(world) -> None:
    db, project, _bkt = world
    _fake, run, _other, workdir = _held_by_a_queued_run(db, project)

    assert settle_run_version(run.id) is False
    assert job.entry(run.id) == Outcome.FAILED
    assert hub._marker_version(workdir) == 1


def test_the_job_settles_once_the_held_sync_is_free(world) -> None:
    db, project, _bkt = world
    _fake, run, other, workdir = _held_by_a_queued_run(db, project)
    assert job.entry(run.id) == Outcome.FAILED

    other.status = RunStatus.COMPLETED
    run.published = True
    db.commit()

    assert job.entry(run.id) == Outcome.SETTLED
    assert (workdir / "results/out.csv").read_bytes() == b"1\n"


def test_a_held_sync_defers_the_study_settlement_until_it_frees(world) -> None:
    db, project, _bkt = world
    _fake, run, other, _workdir = _held_by_a_queued_run(
        db, project, study_id=study_of(db, project).id
    )

    assert job.entry(run.id) == Outcome.FAILED
    assert _open_settles(db, run) == 0

    other.status = RunStatus.COMPLETED
    db.commit()

    assert job.entry(run.id) == Outcome.SETTLED
    assert _open_settles(db, run) == 1


def _pulled(db: Session, project: Project, *, mark_fails: bool = False):
    """A run whose cluster holds a one-file proposal, its blob in the hub tier."""
    from runner.plugin.pypsa_app_snapshot._walk import tier_object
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


def test_an_unclaimed_queued_run_does_not_hold_the_sync(world) -> None:
    db, project, _bkt = world
    _fake, run, other, workdir = _behind_a_queued_run(db, project)
    run.published = True
    queue.enqueue(db, "proposal", run.id, group_key=f"project:{project.id}")
    db.commit()

    assert job.entry(run.id) == Outcome.SETTLED
    assert hub._marker_version(workdir) == 2
    db.expire_all()
    db.commit()
    claimed = queue.claim_job(db, kinds=["run"], claimed_by=uuid.uuid4())
    assert claimed is not None
    assert claimed.ref_id == other.id


def test_a_pending_edit_does_not_deadlock_a_delivered_proposal(world) -> None:
    from pypsa_app.worker.jobs import publish as publish_job

    db, project, _bkt = world
    _fake, run, _other, _workdir = _behind_a_queued_run(db, project)
    run.published = True
    queue.enqueue(db, "proposal", run.id, group_key=f"project:{project.id}")
    hub.request_publish(db, project.id, cause="write")
    db.commit()

    proposal = job.entry(run.id)
    snoozed = publish_job._waiting_for_live_run(project.id)
    db.expire_all()
    db.commit()
    claimed = queue.claim_job(db, kinds=["run"], claimed_by=uuid.uuid4())
    # Some job of the three must make progress.
    assert proposal == Outcome.SETTLED or not snoozed or claimed is not None, (
        f"proposal={proposal} publish snoozed={snoozed} run claimed={claimed}"
    )
