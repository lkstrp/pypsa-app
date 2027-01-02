"""The `stop` job: a run's unconfirmed cancel, retried and metered until it lands."""

from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from pypsa_app.backend.database import db_now, new_session
from pypsa_app.backend.errors import NotFoundError, UnavailableError
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.jobs.queue import Outcome
from pypsa_app.backend.models import (
    ComputeBackendRow,
    LedgerEntry,
    Run,
    RunStatus,
    utcnow,
)
from pypsa_app.backend.services.runs.budget import cancel_for_budget
from pypsa_app.backend.services.runs.reconcile import sweep_stuck_runs
from pypsa_app.backend.services.runs.status import (
    REASON_BUDGET,
    REASON_JOB_UNKNOWN,
    REASON_TIMED_OUT,
)
from pypsa_app.worker.jobs import stop as job
from pypsa_app.worker.jobs.run import WorkflowFailedError
from runner._models import JobStatusResponse, UsageSample
from tests.support.fakes.compute import (
    FakeComputeBackend,
    LockProbeBackend,
    delete_run,
    install_fake_backend,
)
from tests.support.jobs import drain_jobs
from tests.support.settings import settings_override
from tests.support.timing import FakeClock, fast_timing
from tests.support.users import add_user
from tests.worker.jobs.run.helpers import (
    _backend,
    _execute,
    _make_checkout_dir,
    _project,
    _queued_run,
)

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.orm import Session


def _sample(seconds: float) -> UsageSample:
    return UsageSample(job_id="vm", unit="core_second", quantity=seconds)


def _handed_over(db: Session) -> Run:
    project = _project(db)
    _make_checkout_dir(project)
    user = add_user(db)
    run = _queued_run(db, project, _backend(db), user_id=user.id)
    run.status = RunStatus.CANCELLED
    queue.mark_done(db, "run", run.id)
    queue.enqueue(db, "stop", run.id, group_key=f"run:{run.id}")
    db.commit()
    return run


def _failing(fake: FakeComputeBackend, exc: Exception) -> None:
    async def cancel(job_id: str, workdir: str) -> JobStatusResponse:
        fake.cancelled.append(job_id)
        raise exc

    fake.cancel = cancel


def _open(run: Run) -> bool:
    with new_session() as peek:
        return queue.open_job(peek, "stop", run.id) is not None


def _billed(db: Session) -> Decimal:
    db.expire_all()
    return sum((r.quantity for r in db.scalars(select(LedgerEntry))), Decimal(0))


def _unwatched(db: Session, backend: ComputeBackendRow, **kwargs: object) -> Run:
    """A run an hour past its start whose worker lost the lease."""
    project = _project(db)
    _make_checkout_dir(project)
    run = _queued_run(db, project, backend, user_id=add_user(db).id, **kwargs)
    run.status = RunStatus.RUNNING
    run.started_at = db_now(-timedelta(hours=1))
    lease = queue.open_job(db, "run", run.id)
    lease.claimed_by = uuid.uuid4()
    lease.lease_until = db_now(-timedelta(seconds=60))
    db.commit()
    return run


async def _monitor_not_found(
    db: Session, cancel_error: Exception | None
) -> tuple[Run, list[datetime]]:
    """Run a microVM run whose monitor is told the job is unknown.

    Return the row and the cancel times.
    """
    project = _project(db)
    _make_checkout_dir(project)
    backend = _backend(db)
    backend.type = "local"
    run = _queued_run(db, project, backend, user_id=add_user(db).id)
    clock = FakeClock()
    running = JobStatusResponse(job_id="x", state="running", vm_cpus=4)
    fake = FakeComputeBackend([running, running, NotFoundError("gone")])
    cancelled_at: list[datetime] = []

    async def cancel(job_id: str, workdir: str) -> JobStatusResponse:
        cancelled_at.append(clock.wall)
        clock.advance(7)
        if cancel_error is not None:
            raise cancel_error
        return JobStatusResponse(job_id=job_id, state="exited")

    fake.cancel = cancel
    install_fake_backend(fake)

    with pytest.raises(WorkflowFailedError):
        await _execute(run, fast_timing(clock, monitor_interval=10.0))

    db.expire_all()
    row = db.get(Run, run.id)
    assert (row.status, row.status_reason) == (RunStatus.CRASHED, REASON_JOB_UNKNOWN)
    return row, cancelled_at


async def test_a_job_unknown_to_the_monitor_is_cancelled_before_the_stop_stamp(
    db: Session,
) -> None:
    row, cancelled_at = await _monitor_not_found(db, None)

    # The cancel takes 7 s, so the stamp is its confirmation and not its start.
    assert [row.stopped_at] == [t + timedelta(seconds=7) for t in cancelled_at]
    assert not _open(row)


async def test_an_unconfirmed_cancel_of_an_unknown_job_opens_the_stop_job(
    db: Session,
) -> None:
    row, cancelled_at = await _monitor_not_found(
        db, UnavailableError("exec host unreachable")
    )

    assert cancelled_at
    assert row.stopped_at is None
    assert _open(row)


def _assert_retried_until_confirmed(run: Run) -> None:
    """Fail the open stop job's cancel once, then let it land."""
    fake = FakeComputeBackend()
    real_cancel = fake.cancel
    _failing(fake, UnavailableError("login node unreachable"))
    install_fake_backend(fake)

    assert job.entry(run.id) == Outcome.FAILED
    assert _open(run)

    fake.cancel = real_cancel
    assert job.entry(run.id) == Outcome.SETTLED
    assert not _open(run)
    assert fake.cancelled == [str(run.id)] * 2
    assert set(fake.resolved_for) == {run.project_id}


def test_the_job_meters_and_retries_until_the_cancel_lands(db: Session) -> None:
    run = _handed_over(db)
    fake = FakeComputeBackend(usage_samples=[[_sample(5)], [_sample(8)]])
    real_cancel = fake.cancel
    _failing(fake, UnavailableError("exec host unreachable"))
    install_fake_backend(fake)

    assert job.entry(run.id) == Outcome.FAILED
    assert _open(run)
    assert _billed(db) == Decimal(5)

    fake.cancel = real_cancel
    assert job.entry(run.id) == Outcome.SETTLED

    assert not _open(run)
    assert fake.cancelled == [str(run.id)] * 2
    assert [call[2] for call in fake.usage_calls] == [False, True]
    assert _billed(db) == Decimal(8)


def test_a_job_the_backend_does_not_know_counts_as_stopped(db: Session) -> None:
    run = _handed_over(db)
    fake = FakeComputeBackend()
    _failing(fake, NotFoundError("no such job"))
    install_fake_backend(fake)

    assert job.entry(run.id) == Outcome.SETTLED
    assert not _open(run)


def test_a_deleted_run_closes_the_job(db: Session) -> None:
    run = _handed_over(db)
    fake = install_fake_backend(FakeComputeBackend())
    db.delete(run)
    db.commit()

    assert job.entry(run.id) == Outcome.SETTLED
    assert not _open(run)
    assert fake.cancelled == []


def test_a_failed_final_sample_keeps_the_job_open(db: Session) -> None:
    run = _handed_over(db)
    fake = install_fake_backend(FakeComputeBackend())

    async def failing_usage(
        job_id: str, workdir: str, *, final: bool = False
    ) -> list[UsageSample]:
        calls.append(final)
        raise UnavailableError("accounting unreachable")

    calls: list[bool] = []
    fake.usage = failing_usage

    # The cancel landed, but the job stays open and retries after its backoff.
    assert job.entry(run.id) == Outcome.FAILED
    assert calls == [True]
    assert _open(run)


def test_a_stop_retry_that_overdraws_a_wallet_cancels_the_users_runs(
    db: Session,
) -> None:
    from pypsa_app.backend.services.metering.wallets import update_wallet

    settings_override(
        mode="server",
        billing={
            "enabled": True,
            "default_monthly_credit": None,
            "backend_core_hour_rates": {},
        },
    )
    run = _handed_over(db)
    settings_override(billing={"backend_core_hour_rates": {run.backend.name: 3.6}})
    update_wallet(db, run.user_id, {"no_limit": False})
    sibling = _queued_run(db, run.project, run.backend, user_id=run.user_id)
    db.commit()
    fake = FakeComputeBackend(usage_samples=[[_sample(10)]])
    _failing(fake, UnavailableError("exec host unreachable"))
    install_fake_backend(fake)

    assert job.entry(run.id) == Outcome.FAILED
    assert _billed(db) == Decimal(10)

    db.expire_all()
    row = db.get(Run, sibling.id)
    assert row.status is RunStatus.CANCELLED
    assert row.status_reason == REASON_BUDGET
    assert _open(sibling)


def test_an_inactive_backend_closes_the_job(db: Session) -> None:
    run = _handed_over(db)
    fake = install_fake_backend(FakeComputeBackend())
    run.backend.is_active = False
    db.commit()

    assert job.entry(run.id) == Outcome.SETTLED
    assert not _open(run)
    assert fake.cancelled == []


def test_a_swept_runs_failed_cancel_is_retried_until_it_lands(db: Session) -> None:
    settings_override(mode="server", runs={"max_duration": 60})
    run = _unwatched(db, _backend(db))
    fake = FakeComputeBackend()
    _failing(fake, UnavailableError("login node unreachable"))
    install_fake_backend(fake)

    assert asyncio.run(sweep_stuck_runs()) == 1
    assert asyncio.run(sweep_stuck_runs()) == 0

    db.expire_all()
    assert (run.status, run.status_reason) == (RunStatus.FAILED, REASON_TIMED_OUT)
    assert _open(run)
    _assert_retried_until_confirmed(run)


def test_a_budget_cancelled_runs_failed_cancel_is_retried_until_it_lands(
    db: Session,
) -> None:
    run = _unwatched(db, _backend(db))

    assert cancel_for_budget(db, run.user_id)

    db.expire_all()
    assert (run.status, run.status_reason) == (RunStatus.CANCELLED, REASON_BUDGET)
    assert _open(run)
    _assert_retried_until_confirmed(run)


def test_a_swept_vm_run_is_stamped_and_billed_to_its_stop(db: Session) -> None:
    settings_override(
        mode="server",
        runs={"max_duration": 60},
        billing={"exec_cpu_hour_rate": 3.6},
    )
    backend = ComputeBackendRow(name="local", type="local", is_active=True)
    db.add(backend)
    db.commit()
    run = _unwatched(db, backend, vm_cpus=2)
    run.launched_at = run.started_at
    db.commit()
    fake = install_fake_backend(FakeComputeBackend())

    assert asyncio.run(sweep_stuck_runs()) == 1
    drain_jobs(kinds=("stop",))

    billed = _billed(db)
    assert fake.cancelled == [str(run.id)]
    assert run.stopped_at is not None
    span = (run.stopped_at - run.launched_at).total_seconds()
    assert span >= 3600
    assert float(billed) == pytest.approx(2 * span, abs=0.01)


def test_the_stop_is_stamped_before_the_final_sample(db: Session) -> None:
    run = _handed_over(db)
    run.vm_cpus = 4
    db.commit()
    fake = install_fake_backend(FakeComputeBackend())
    asked_at: list[datetime] = []
    fake.on_usage = lambda _final: asked_at.append(utcnow())

    assert job.entry(run.id) == Outcome.SETTLED

    db.expire_all()
    (asked,) = asked_at
    assert run.stopped_at is not None
    assert run.stopped_at <= asked


def test_the_database_is_free_to_write_during_the_final_sample(db: Session) -> None:
    if db.get_bind().dialect.name != "sqlite":
        pytest.skip("only SQLite has one write lock")
    run = _handed_over(db)
    fake = LockProbeBackend()
    install_fake_backend(fake)

    assert job.entry(run.id) == Outcome.SETTLED

    assert fake.lock_probes == [(True, None)]


@pytest.mark.parametrize(
    "answer",
    [[_sample(5)], UnavailableError("sacct down")],
    ids=["sampled", "usage_failed"],
)
def test_a_run_deleted_during_the_final_sample_closes_the_job(
    db: Session, answer: list[UsageSample] | Exception
) -> None:
    settings_override(
        mode="server", billing={"enabled": True, "default_monthly_credit": None}
    )
    run = _handed_over(db)
    run_id = run.id
    fake = install_fake_backend(FakeComputeBackend(usage_samples=[answer]))
    fake.on_usage = lambda _final: delete_run(run_id)

    assert job.entry(run_id) == Outcome.SETTLED

    assert len(fake.usage_calls) == 1
    with new_session() as peek:
        assert queue.open_job(peek, "stop", run_id) is None
    assert _billed(db) == Decimal(0)
