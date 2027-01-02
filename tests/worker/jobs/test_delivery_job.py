"""The `delivery` job: a run's undelivered results, retried until it lands."""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from pypsa_app.backend.jobs import queue
from pypsa_app.backend.jobs.queue import TASK_ATTEMPTS_CAP, Outcome
from pypsa_app.backend.models import Job, Project, Run, RunDelivery, RunStatus, StudyRun
from pypsa_app.backend.services.networks.reconcile import settle_run_version
from pypsa_app.backend.services.projects import publish as hub
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.worker.jobs import delivery as job
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend
from tests.support.hubstore import hub_bucket
from tests.support.study import study_of
from tests.support.tool_calls import running_tool_call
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
    fake.delivery_answer = state
    run = _queued_run(db, project, _backend(db), **kwargs)
    run.delivery = RunDelivery.PENDING
    db.commit()
    return fake, run


def test_none_clears_the_flag(world) -> None:
    db, project, _bkt = world
    _fake, run = _unpublished(db, project, "none")

    assert job.entry(run.id) == Outcome.SETTLED

    db.expire_all()
    assert db.get(Run, run.id).delivery == RunDelivery.NONE


def test_a_published_run_is_settled_without_delivery(world) -> None:
    db, project, _bkt = world
    fake, run = _unpublished(db, project, "delivered")
    run.delivery = RunDelivery.DONE
    db.commit()

    assert job.entry(run.id) == Outcome.SETTLED
    assert fake.deliveries == []
    assert _open_settles(db, run) == 0  # it has no study


def _open_settles(db: Session, run: Run) -> int:
    db.expire_all()
    return db.scalar(
        sa.select(sa.func.count(Job.id)).where(
            Job.kind == "settle", Job.ref_id == run.id, Job.done_at.is_(None)
        )
    )


# The fake delivers nothing, so only `none` touches the flag.
@pytest.mark.parametrize(
    ("state", "delivery"),
    [("delivered", RunDelivery.PENDING), ("none", RunDelivery.NONE)],
)
def test_closing_the_job_queues_the_deferred_study_settlement(
    *, world, state: str, delivery: RunDelivery
) -> None:
    db, project, _bkt = world
    fake, run = _unpublished(db, project, "pending", study_id=study_of(db, project).id)

    assert job.entry(run.id) == Outcome.FAILED
    assert _open_settles(db, run) == 0

    fake.delivery_answer = state
    assert job.entry(run.id) == Outcome.SETTLED
    assert _open_settles(db, run) == 1
    assert [p[0] for p in fake.deliveries] == [str(run.id)] * 2
    assert set(fake.resolved_for) == {run.project_id}
    assert db.get(Run, run.id).delivery == delivery


def _open_delivery(db: Session, run: Run, attempts: int) -> None:
    queue.enqueue(db, "delivery", run.id, group_key=f"project:{run.project_id}")
    db.flush()
    db.execute(
        sa.update(Job)
        .where(Job.kind == "delivery", Job.ref_id == run.id)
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
    _open_delivery(db, run, TASK_ATTEMPTS_CAP + 1)

    assert job.entry(run.id) == Outcome.FAILED

    row = _verdict(db, run)
    assert row is not None
    assert row.verdict == "infra-error"
    assert [f["code"] for f in row.findings] == ["proposal-undelivered"]
    assert _open_settles(db, run) == 0

    # Delivery keeps retrying, and a late landing re-settles the study.
    fake.delivery_answer = "delivered"
    assert job.entry(run.id) == Outcome.SETTLED
    assert _open_settles(db, run) == 1


def test_past_the_cap_the_verdict_is_written_before_delivery(world) -> None:
    db, project, _bkt = world
    fake, run = _unpublished(db, project, "pending", study_id=study_of(db, project).id)
    _open_delivery(db, run, TASK_ATTEMPTS_CAP + 1)

    def crash() -> None:
        raise SystemExit(1)

    fake.on_delivery = crash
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
    run.delivery = RunDelivery.DONE
    db.commit()
    _open_delivery(db, run, TASK_ATTEMPTS_CAP + 1)

    assert job.entry(run.id) == Outcome.FAILED
    row = _verdict(db, run)
    assert row is None or row.verdict is None


def test_a_proposal_under_the_cap_leaves_the_study_unsettled(world) -> None:
    db, project, _bkt = world
    _fake, run = _unpublished(db, project, "pending", study_id=study_of(db, project).id)
    _open_delivery(db, run, TASK_ATTEMPTS_CAP)

    assert job.entry(run.id) == Outcome.FAILED
    row = _verdict(db, run)
    assert row is None or row.verdict is None


def test_a_backendless_run_closes_the_job_and_queues_the_settlement(world) -> None:
    db, project, _bkt = world
    fake, run = _unpublished(db, project, "pending", study_id=study_of(db, project).id)
    run.backend_id = None
    db.commit()

    assert job.entry(run.id) == Outcome.SETTLED
    assert fake.deliveries == []
    assert _open_settles(db, run) == 1
    db.expire_all()
    assert db.get(Run, run.id).delivery == RunDelivery.NONE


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


def test_a_held_sync_defers_the_study_settlement_until_it_frees(world) -> None:
    db, project, _bkt = world
    _fake, run, other, workdir = _held_by_a_queued_run(
        db, project, study_id=study_of(db, project).id
    )
    assert settle_run_version(run.id) is False

    assert job.entry(run.id) == Outcome.FAILED
    assert _open_settles(db, run) == 0
    assert hub._marker_version(workdir) == 1

    other.status = RunStatus.COMPLETED
    db.commit()

    assert job.entry(run.id) == Outcome.SETTLED
    assert _open_settles(db, run) == 1
    assert hub._marker_version(workdir) == 2
    assert (workdir / "results/out.csv").read_bytes() == b"1\n"


def test_a_running_tool_call_holds_the_sync_of_a_finished_run(world) -> None:
    db, project, _bkt = world
    _fake, run, _other, workdir = _behind_a_queued_run(db, project)

    # The pool is left last, so a sync that waits fails the test instead of hanging it.
    with ThreadPoolExecutor(1) as pool, running_tool_call(project.id):
        settled = pool.submit(settle_run_version, run.id, started_only=True)
        assert settled.result(timeout=10) is False
    assert hub._marker_version(workdir) == 1

    assert settle_run_version(run.id, started_only=True) is True
    assert hub._marker_version(workdir) == 2


def test_an_unclaimed_queued_run_does_not_hold_the_sync(world) -> None:
    db, project, _bkt = world
    _fake, run, other, workdir = _behind_a_queued_run(db, project)
    run.delivery = RunDelivery.DONE
    queue.enqueue(db, "delivery", run.id, group_key=f"project:{project.id}")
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
    run.delivery = RunDelivery.DONE
    queue.enqueue(db, "delivery", run.id, group_key=f"project:{project.id}")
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
