"""The `meter` job: a settled run's missing final sample, retried until it is taken."""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.jobs.queue import METER_ATTEMPTS_CAP, Outcome
from pypsa_app.backend.models import BackendType, LedgerEntry, Run, RunStatus
from pypsa_app.worker.jobs import meter as job
from runner._models import UsageSample
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend
from tests.support.users import add_user
from tests.worker.jobs.run.helpers import (
    _backend,
    _make_clone_dir,
    _project,
    _queued_run,
)

if TYPE_CHECKING:
    import pytest
    from sqlalchemy.orm import Session


def _sample(seconds: float) -> UsageSample:
    return UsageSample(
        job_id="j1", unit="core_second", quantity=seconds, watermark=seconds
    )


def _handed_over(db: Session) -> Run:
    project = _project(db)
    _make_clone_dir(project)
    backend = _backend(db)
    backend.type = BackendType.SLURM_SSH
    user = add_user(db)
    run = _queued_run(db, project, backend, user_id=user.id)
    run.status = RunStatus.COMPLETED
    queue.mark_done(db, "run", run.id)
    queue.enqueue(db, "meter", run.id, group_key=f"run:{run.id}")
    db.commit()
    return run


def _open(run: Run) -> bool:
    with new_session() as peek:
        return queue.open_job(peek, "meter", run.id) is not None


def _billed(db: Session) -> Decimal:
    db.expire_all()
    return sum((r.quantity for r in db.scalars(select(LedgerEntry))), Decimal(0))


def test_the_job_retries_until_the_final_sample_is_taken(db: Session) -> None:
    run = _handed_over(db)
    fake = FakeComputeBackend(
        usage_samples=[UnavailableError("sacct down"), [_sample(8)]]
    )
    install_fake_backend(fake)

    assert job.entry(run.id) == Outcome.FAILED
    assert _open(run)
    assert _billed(db) == Decimal(0)

    assert job.entry(run.id) == Outcome.SETTLED

    assert not _open(run)
    assert [call[2] for call in fake.usage_calls] == [True, True]
    assert _billed(db) == Decimal(8)


def test_a_deleted_run_closes_the_job(db: Session) -> None:
    run = _handed_over(db)
    fake = install_fake_backend(FakeComputeBackend())
    db.delete(run)
    db.commit()

    assert job.entry(run.id) == Outcome.SETTLED
    assert not _open(run)
    assert fake.usage_calls == []


def test_past_the_attempts_cap_the_job_gives_up(
    db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    run = _handed_over(db)
    fake = install_fake_backend(FakeComputeBackend())
    job_row = queue.open_job(db, "meter", run.id)
    assert job_row is not None
    job_row.attempts = METER_ATTEMPTS_CAP + 1
    db.commit()

    with caplog.at_level(logging.WARNING):
        assert job.entry(run.id) == Outcome.SETTLED

    assert not _open(run)
    assert fake.usage_calls == []
    assert any("Meter gave up" in r.getMessage() for r in caplog.records)
