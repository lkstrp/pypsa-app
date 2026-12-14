"""The `stop` job: a run's unconfirmed cancel, retried and metered until it lands."""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import NotFoundError, UnavailableError
from pypsa_app.backend.jobs import Outcome
from pypsa_app.backend.models import LedgerEntry, Run, RunStatus
from pypsa_app.worker.jobs import stop as job
from runner.models import JobStatusResponse, UsageSample
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend
from tests.support.users import add_user
from tests.worker.jobs.run.helpers import (
    _backend,
    _make_clone_dir,
    _project,
    _queued_run,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def _sample(seconds: float) -> UsageSample:
    return UsageSample(
        job_id="vm", unit="core_second", quantity=seconds, watermark=seconds
    )


def _handed_over(db: Session) -> Run:
    project = _project(db)
    _make_clone_dir(project)
    user = add_user(db)
    run = _queued_run(db, project, _backend(db), user_id=user.id)
    run.status = RunStatus.CANCELLED
    jobs.mark_done(db, "run", run.id)
    jobs.enqueue(db, "stop", run.id, group_key=f"run:{run.id}")
    db.commit()
    return run


def _failing(fake: FakeComputeBackend, exc: Exception) -> None:
    async def cancel(job_id: str, workdir: str) -> JobStatusResponse:
        fake.cancelled.append(job_id)
        raise exc

    fake.cancel = cancel  # type: ignore[method-assign]


def _open(run: Run) -> bool:
    with new_session() as peek:
        return jobs.open_job(peek, "stop", run.id) is not None


def _billed(db: Session) -> Decimal:
    db.expire_all()
    return sum((r.quantity for r in db.scalars(select(LedgerEntry))), Decimal(0))


def test_the_job_meters_and_retries_until_the_cancel_lands(db: Session) -> None:
    run = _handed_over(db)
    fake = FakeComputeBackend(usage_samples=[[_sample(5)], [_sample(8)]])
    real_cancel = fake.cancel
    _failing(fake, UnavailableError("exec host unreachable"))
    install_fake_backend(fake)

    assert job.entry(run.id) == Outcome.FAILED
    assert _open(run)
    assert _billed(db) == Decimal(5)

    fake.cancel = real_cancel  # type: ignore[method-assign]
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
    fake.usage = failing_usage  # type: ignore[method-assign]

    # The cancel landed, but the job stays open and retries after its backoff.
    assert job.entry(run.id) == Outcome.FAILED
    assert calls == [True]
    assert _open(run)


def test_a_stop_retry_that_overdraws_a_hard_wallet_cancels_the_users_runs(
    db: Session,
) -> None:
    from pypsa_app.backend.services.metering import update_wallet
    from pypsa_app.backend.services.runs.status import REASON_BUDGET
    from tests.support.settings import settings_override

    settings_override(
        mode="server",
        billing_enabled=True,
        billing_default_monthly_credit=None,
        billing_backend_core_hour_rates={},
    )
    run = _handed_over(db)
    settings_override(billing_backend_core_hour_rates={run.backend.name: 3.6})
    update_wallet(db, run.user_id, {"hard_limit": True})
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


def test_a_wallet_settled_sibling_whose_cancel_fails_keeps_a_stop_job(
    db: Session,
) -> None:
    from pypsa_app.backend.services.metering import update_wallet
    from tests.support.settings import settings_override

    settings_override(
        mode="server",
        billing_enabled=True,
        billing_default_monthly_credit=None,
        billing_backend_core_hour_rates={},
    )
    run = _handed_over(db)
    settings_override(billing_backend_core_hour_rates={run.backend.name: 3.6})
    update_wallet(db, run.user_id, {"hard_limit": True})
    sibling = _queued_run(db, run.project, run.backend, user_id=run.user_id)
    sibling.status = RunStatus.RUNNING
    db.commit()
    fake = FakeComputeBackend(usage_samples=[[_sample(10)]])
    _failing(fake, UnavailableError("exec host unreachable"))
    install_fake_backend(fake)

    assert job.entry(run.id) == Outcome.FAILED

    db.expire_all()
    assert db.get(Run, sibling.id).status is RunStatus.CANCELLED
    assert str(sibling.id) in fake.cancelled
    assert _open(sibling), "the sibling's failed cancel is never retried"


def test_a_wallet_settled_microvm_stamps_its_stop_at_the_confirmed_cancel(
    db: Session,
) -> None:
    from datetime import UTC, datetime

    from pypsa_app.backend.services.metering import update_wallet
    from tests.support.settings import settings_override

    settings_override(
        mode="server",
        billing_enabled=True,
        billing_default_monthly_credit=None,
        billing_backend_core_hour_rates={},
    )
    run = _handed_over(db)
    settings_override(billing_backend_core_hour_rates={run.backend.name: 3.6})
    update_wallet(db, run.user_id, {"hard_limit": True})
    sibling = _queued_run(db, run.project, run.backend, user_id=run.user_id)
    sibling.status = RunStatus.RUNNING
    sibling.vm_cpus = 2
    sibling.launched_at = datetime.now(UTC)
    db.commit()
    fake = FakeComputeBackend(usage_samples=[[_sample(10)]])
    real_cancel = fake.cancel

    async def cancel(job_id: str, workdir: str) -> JobStatusResponse:
        if job_id == str(run.id):
            fake.cancelled.append(job_id)
            raise UnavailableError("exec host unreachable")
        return await real_cancel(job_id, workdir)

    fake.cancel = cancel  # type: ignore[method-assign]
    install_fake_backend(fake)

    assert job.entry(run.id) == Outcome.FAILED

    db.expire_all()
    assert str(sibling.id) in fake.cancelled
    assert db.get(Run, sibling.id).stopped_at is not None, (
        "the confirmed immediate cancel leaves the billing cutoff to the stop job"
    )
