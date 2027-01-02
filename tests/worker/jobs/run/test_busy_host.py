"""Run job launch against a busy exec host."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    Run,
    RunStatus,
    User,
    UserStatus,
)
from pypsa_app.backend.services.runs.compute import BackendBusyError
from pypsa_app.backend.services.runs.status import REASON_ACCESS_LOST
from pypsa_app.worker.jobs.run import execute_run
from runner._models import JobStatusResponse
from tests.support.fakes.compute import (
    FakeComputeBackend,
    install_fake_backend,
)
from tests.support.timing import FakeClock, fast_timing

if TYPE_CHECKING:
    import pytest
    from sqlalchemy.orm import Session


from tests.worker.jobs.run.helpers import (
    RunWorld,
    _execute,
    _queued_run,
)

# --- a busy exec host: launch polls create -----------------------------------


async def test_launch_polls_through_busy_503s_then_launches(
    db: Session, monkeypatch: pytest.MonkeyPatch, run_world: RunWorld
) -> None:
    project, backend_row = run_world
    run = _queued_run(db, project, backend_row)
    busy = BackendBusyError("the exec host has no free slot")
    fake = FakeComputeBackend(
        [busy, busy, JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(fake)
    clock = FakeClock()

    await execute_run(
        run.id,
        adoption=False,
        timing=fast_timing(clock, busy_poll_seconds=10.0, monitor_interval=0.0),
    )

    assert len(fake.created) == 3
    assert clock.now == 20.0
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.COMPLETED


async def test_launch_busy_poll_aborts_when_the_row_settles(
    db: Session, monkeypatch: pytest.MonkeyPatch, run_world: RunWorld
) -> None:
    project, backend_row = run_world
    run = _queued_run(db, project, backend_row)

    class _SettlingBusyBackend(FakeComputeBackend):
        async def create(self, job_id, spec):
            with new_session() as session:
                row = session.get(Run, run.id)
                row.status = RunStatus.CANCELLED
                session.commit()
            return await super().create(job_id, spec)

    fake = _SettlingBusyBackend([BackendBusyError("the exec host has no free slot")])
    install_fake_backend(fake)

    await _execute(run)

    assert len(fake.created) == 1
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.CANCELLED


async def test_access_lost_during_the_busy_poll_cancels_before_the_next_create(
    db: Session, run_world: RunWorld
) -> None:
    project, backend_row = run_world
    run = _queued_run(db, project, backend_row)

    class _DisablingBusyBackend(FakeComputeBackend):
        async def create(self, job_id, spec):
            with new_session() as session:
                user = session.get(User, session.get(Run, run.id).user_id)
                user.status = UserStatus.DISABLED
                session.commit()
            return await super().create(job_id, spec)

    # A free slot on the second poll, so a missing check launches and ends the run.
    fake = _DisablingBusyBackend(
        [
            BackendBusyError("the exec host has no free slot"),
            JobStatusResponse(job_id="x", state="exited", exit_code=0),
        ]
    )
    install_fake_backend(fake)

    await _execute(run)

    assert len(fake.created) == 1
    assert fake.cancelled == []
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CANCELLED
    assert row.status_reason == REASON_ACCESS_LOST
