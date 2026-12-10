"""The `proposal` job: a run's undelivered proposal, retried until it lands."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from pypsa_app.backend import jobs
from pypsa_app.backend.jobs import TASK_ATTEMPTS_CAP, Outcome
from pypsa_app.backend.models import Job, Run, RunStatus, StudyRun
from pypsa_app.backend.services.projects import publish as hub
from pypsa_app.backend.workdir.paths import project_dir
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
    from pypsa_app.backend.models import Project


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

    hub.settle_run_version(run.id)

    assert (workdir / "results/out.csv").read_bytes() == b"1\n"
    assert hub._marker_version(workdir) == 2


def _open_proposal(db: Session, run: Run, attempts: int) -> None:
    jobs.enqueue(db, "proposal", run.id, group_key=f"project:{run.project_id}")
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


def _held_by_a_queued_run(db: Session, project: Project, **kwargs: object):
    """A completed run with a delivered proposal whose snapshot v2 the workdir, still
    at v1, cannot take because another run is queued on the project."""
    put_file(project, "a.txt", b"a")
    hub.publish_project(project.id)
    put_file(project, "results/out.csv", b"1\n")
    hub.publish_project(project.id)
    workdir = project_dir(project)
    (workdir / "results/out.csv").unlink()
    hub._write_marker(workdir, 1)
    fake, run = _unpublished(db, project, "delivered", **kwargs)
    run.status = RunStatus.COMPLETED
    db.commit()
    other = _queued_run(db, project, _backend(db))
    return fake, run, other, workdir


def test_a_sync_held_by_a_queued_run_keeps_the_job_open(world) -> None:
    db, project, _bkt = world
    _fake, run, _other, workdir = _held_by_a_queued_run(db, project)

    assert hub.settle_run_version(run.id) is False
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
