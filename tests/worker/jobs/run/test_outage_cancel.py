"""A cancel that arrives while the execution backend is unavailable."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import Run, RunDelivery, RunStatus
from pypsa_app.backend.services.runs import console
from pypsa_app.backend.services.runs.status import (
    REASON_BACKEND_UNREACHABLE,
    REASON_BUDGET,
    REASON_SUBMIT_FAILED,
)
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.worker.jobs.run import LAUNCH_ATTEMPTS, WorkflowFailedError
from runner._models import JobStatusResponse
from tests.support.delivery import run_dir
from tests.support.fakes.compute import install_fake_backend
from tests.support.hubstore import private_bucket  # noqa: F401
from tests.support.timing import fast_timing
from tests.support.users import add_user
from tests.worker.jobs.run.helpers import (
    RunWorld,
    _adopt,
    _budget_cancel,
    _claim,
    _execute,
    _one_failed_status_read,
    _OutageBackend,
    _queued_run,
    _running_run,
    _settle_cancelled,
    _user_cancel,
)

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable

    from sqlalchemy.orm import Session

RUNNING = JobStatusResponse(job_id="x", state="running")
EXITED = JobStatusResponse(job_id="x", state="exited", exit_code=143)
DOWN = UnavailableError("backend down")

# The deadline passes after 5 failed polls, far below the default cap of 120.
DEADLINE = {"settled_exit_timeout": 5, "monitor_interval": 1}


def _claimed_run(db: Session, world: RunWorld) -> Run:
    """A queued run with a user, its job held by a worker."""
    run = _queued_run(db, world.project, world.backend, user_id=add_user(db).id)
    _claim(db, run)
    return run


def _ending(run: Run) -> tuple[RunStatus, str | None]:
    with new_session() as peek:
        row = peek.get(Run, run.id)
        return row.status, row.status_reason


def _stop_job_open(run: Run) -> bool:
    with new_session() as peek:
        return queue.open_job(peek, "stop", run.id) is not None


class _FlagsOnFirstPoll(_OutageBackend):
    """Asks for the budget cancel during the first status poll, which still answers."""

    def __init__(
        self,
        statuses: list[JobStatusResponse | Exception],
        run_id: uuid.UUID,
        *,
        console: list[str | Exception] = (),
    ) -> None:
        super().__init__(statuses, console=console)
        self._run_id = run_id

    async def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        if self.polls == 0:
            with new_session() as other:
                _budget_cancel(self._run_id)(other)
        return await super().status(job_id, workdir)


class _ExitsOnSecondCancel(_OutageBackend):
    """Loses the first cancel, then exits with a last line on the second."""

    async def cancel(self, job_id: str, workdir: str) -> JobStatusResponse:
        self.cancel_down = not self.cancelled
        result = await super().cancel(job_id, workdir)
        self._statuses, self._console = [EXITED], ["last\n"]
        return result


# --- unchanged endings ---------------------------------------------------------


async def test_monitor_outage_without_a_cancel_crashes_at_the_poll_cap(
    db: Session, run_world: RunWorld
) -> None:
    run = _claimed_run(db, run_world)
    fake = _OutageBackend([RUNNING, RUNNING, DOWN])
    install_fake_backend(fake)

    with pytest.raises(WorkflowFailedError):
        await _execute(run, fast_timing(max_monitor_errors=3))

    assert _ending(run) == (RunStatus.CRASHED, REASON_BACKEND_UNREACHABLE)
    assert _stop_job_open(run)


async def test_launch_outage_without_a_cancel_fails_after_the_retries(
    db: Session, run_world: RunWorld
) -> None:
    run = _claimed_run(db, run_world)
    fake = _OutageBackend([DOWN])
    install_fake_backend(fake)

    with pytest.raises(UnavailableError):
        await _execute(run)

    assert _ending(run) == (RunStatus.FAILED, REASON_SUBMIT_FAILED)
    assert len(fake.created) == LAUNCH_ATTEMPTS + 1
    assert _stop_job_open(run)


async def test_cancel_flagged_at_the_last_good_poll_keeps_its_reason(
    db: Session, run_world: RunWorld
) -> None:
    run = _claimed_run(db, run_world)
    fake = _FlagsOnFirstPoll([RUNNING, RUNNING, DOWN], run.id)
    install_fake_backend(fake)

    await _execute(run, fast_timing(settled_exit_timeout=5, monitor_interval=1))

    assert _ending(run) == (RunStatus.CANCELLED, REASON_BUDGET)
    assert _stop_job_open(run)


async def test_blip_after_a_cancel_still_observes_the_exit(
    db: Session, run_world: RunWorld
) -> None:
    run = _claimed_run(db, run_world)
    fake = _FlagsOnFirstPoll(
        [RUNNING, RUNNING, DOWN, DOWN, EXITED],
        run.id,
        console=["first\n", "last\n"],
    )
    install_fake_backend(fake)

    await _execute(run, fast_timing(settled_exit_timeout=30, monitor_interval=1))

    assert _ending(run) == (RunStatus.CANCELLED, REASON_BUDGET)
    assert "last\n" in console.tail(run.id, 1 << 20)
    assert not _stop_job_open(run)


# --- cancel during a monitor outage --------------------------------------------


@pytest.mark.parametrize(
    ("cancel", "reason"),
    [
        pytest.param(_user_cancel, None, id="user"),
        pytest.param(_budget_cancel, REASON_BUDGET, id="budget"),
    ],
)
async def test_cancel_during_a_monitor_outage_ends_cancelled_at_the_deadline(
    db: Session,
    run_world: RunWorld,
    cancel: Callable[[uuid.UUID], Callable[[Session], object]],
    reason: str | None,
) -> None:
    run = _claimed_run(db, run_world)
    fake = _OutageBackend([RUNNING, RUNNING, DOWN], cancel(run.id))
    install_fake_backend(fake)

    await _execute(run, fast_timing(**DEADLINE))

    assert _ending(run) == (RunStatus.CANCELLED, reason)
    assert _stop_job_open(run)
    assert fake.polls < 10
    # The monitor's one cancel and the epilogue's retry.
    assert fake.cancelled == [str(run.id)] * 2


async def test_cancelled_run_reaching_the_poll_cap_first_ends_cancelled(
    db: Session, run_world: RunWorld
) -> None:
    run = _claimed_run(db, run_world)
    fake = _OutageBackend([RUNNING, RUNNING, DOWN], _user_cancel(run.id))
    install_fake_backend(fake)

    await _execute(run, fast_timing(max_monitor_errors=3, settled_exit_timeout=1000))

    assert _ending(run) == (RunStatus.CANCELLED, None)
    assert _stop_job_open(run)


@pytest.mark.parametrize(
    ("cancel", "reason"),
    [
        pytest.param(_budget_cancel, REASON_BUDGET, id="cancelled"),
        pytest.param(
            lambda run_id: _settle_cancelled(run_id, "by another writer"),
            "by another writer",
            id="settled-elsewhere",
        ),
    ],
)
async def test_adopted_run_with_no_status_yet_ends_cancelled(
    db: Session,
    run_world: RunWorld,
    cancel: Callable[[uuid.UUID], Callable[[Session], object]],
    reason: str,
) -> None:
    run = _running_run(
        db, run_world.project, run_world.backend, user_id=add_user(db).id
    )
    _claim(db, run)
    fake = _OutageBackend([DOWN], cancel(run.id))
    install_fake_backend(fake)

    await _adopt(run, fast_timing(**DEADLINE))

    assert _ending(run) == (RunStatus.CANCELLED, reason)
    assert _stop_job_open(run)
    assert fake.polls < 10


async def test_failed_flag_read_is_retried_on_the_next_tick(
    db: Session,
    run_world: RunWorld,
    caplog: pytest.LogCaptureFixture,
) -> None:
    run = _claimed_run(db, run_world)

    with _one_failed_status_read() as fail_next_read:

        def cancel_then_break_one_read(session: Session) -> None:
            _user_cancel(run.id)(session)
            fail_next_read()

        fake = _OutageBackend([RUNNING, RUNNING, DOWN], cancel_then_break_one_read)
        install_fake_backend(fake)

        await _execute(run, fast_timing(**DEADLINE))

    assert _ending(run) == (RunStatus.CANCELLED, None)
    assert _stop_job_open(run)
    failed_reads = [
        r
        for r in caplog.records
        if r.levelname == "WARNING" and r.exc_info and "db blip" in str(r.exc_info[1])
    ]
    assert len(failed_reads) == 1


async def test_exit_seen_before_the_deadline_drains_the_console(
    db: Session, run_world: RunWorld
) -> None:
    run = _claimed_run(db, run_world)
    fake = _OutageBackend(
        [RUNNING, RUNNING, DOWN, DOWN, EXITED],
        _user_cancel(run.id),
        console=["first\n", "last\n"],
    )
    install_fake_backend(fake)

    await _execute(run, fast_timing(settled_exit_timeout=30, monitor_interval=1))

    assert _ending(run) == (RunStatus.CANCELLED, None)
    assert "last\n" in console.tail(run.id, 1 << 20)
    assert not _stop_job_open(run)


async def test_cancel_lost_in_a_blip_is_resent_once_the_backend_answers(
    db: Session, run_world: RunWorld
) -> None:
    run = _claimed_run(db, run_world)
    fake = _ExitsOnSecondCancel([RUNNING, RUNNING, DOWN, RUNNING], _user_cancel(run.id))
    install_fake_backend(fake)

    await _execute(run, fast_timing(**DEADLINE))

    assert _ending(run) == (RunStatus.CANCELLED, None)
    assert "last\n" in console.tail(run.id, 1 << 20)
    assert not _stop_job_open(run)


async def test_cancel_confirmed_during_the_outage_opens_no_stop_job(
    db: Session, run_world: RunWorld
) -> None:
    run = _claimed_run(db, run_world)
    fake = _OutageBackend([RUNNING, RUNNING, DOWN], _user_cancel(run.id))
    fake.cancel_down = False
    install_fake_backend(fake)

    await _execute(run, fast_timing(**DEADLINE))

    assert _ending(run) == (RunStatus.CANCELLED, None)
    assert fake.cancelled == [str(run.id)]
    assert not _stop_job_open(run)


async def test_cancel_while_an_exited_job_fails_to_drain_sends_no_stop(
    db: Session, run_world: RunWorld
) -> None:
    run = _claimed_run(db, run_world)
    fake = _OutageBackend([RUNNING, EXITED], _user_cancel(run.id), console=[DOWN])
    install_fake_backend(fake)

    await _execute(run, fast_timing(**DEADLINE))

    assert _ending(run) == (RunStatus.CANCELLED, None)
    assert fake.polls < 10
    assert fake.cancelled == []
    assert not _stop_job_open(run)


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param(DEADLINE, id="deadline"),
        pytest.param(
            {"max_monitor_errors": 3, "settled_exit_timeout": 1000}, id="poll-cap"
        ),
    ],
)
async def test_cancel_during_an_outage_after_the_exit_ends_by_the_exit_code(
    db: Session, run_world: RunWorld, overrides: dict[str, int]
) -> None:
    run = _claimed_run(db, run_world)
    exited = JobStatusResponse(job_id="x", state="exited", exit_code=0)

    def cancel_on_the_next_outage(_session: Session) -> None:
        fake.on_outage = _user_cancel(run.id)

    fake = _OutageBackend(
        [RUNNING, exited, DOWN], cancel_on_the_next_outage, console=[DOWN]
    )
    install_fake_backend(fake)

    await _execute(run, fast_timing(**overrides))

    assert _ending(run) == (RunStatus.COMPLETED, None)
    assert fake.polls < 10
    assert fake.cancelled == []


# --- cancel during a launch outage ---------------------------------------------


@pytest.mark.parametrize(
    ("cancel", "reason"),
    [
        pytest.param(_user_cancel, None, id="user"),
        pytest.param(_budget_cancel, REASON_BUDGET, id="budget"),
        pytest.param(
            lambda run_id: _settle_cancelled(run_id, "by another writer"),
            "by another writer",
            id="settled-elsewhere",
        ),
    ],
)
async def test_cancel_during_a_launch_outage_ends_cancelled_without_a_retry(
    db: Session,
    run_world: RunWorld,
    cancel: Callable[[uuid.UUID], Callable[[Session], object]],
    reason: str | None,
) -> None:
    run = _claimed_run(db, run_world)
    fake = _OutageBackend([DOWN], cancel(run.id))
    install_fake_backend(fake)

    await _execute(run)

    assert _ending(run) == (RunStatus.CANCELLED, reason)
    assert _stop_job_open(run)
    assert len(fake.created) == 1


async def test_cancel_while_the_env_check_is_unavailable_ends_cancelled(
    db: Session, run_world: RunWorld
) -> None:
    run = _claimed_run(db, run_world)
    fake = _OutageBackend([RUNNING], _user_cancel(run.id))
    fake.env_down = True
    install_fake_backend(fake)

    await _execute(run)

    assert _ending(run) == (RunStatus.CANCELLED, None)
    assert _stop_job_open(run)
    assert fake.created == []


async def test_cancel_during_the_last_launch_attempt_ends_cancelled(
    db: Session, run_world: RunWorld
) -> None:
    run = _claimed_run(db, run_world)
    fake = _OutageBackend([DOWN])

    def cancel_on_the_last_attempt(session: Session) -> None:
        if len(fake.created) <= LAUNCH_ATTEMPTS:
            fake.on_outage = cancel_on_the_last_attempt
            return
        _user_cancel(run.id)(session)

    fake.on_outage = cancel_on_the_last_attempt
    install_fake_backend(fake)

    await _execute(run)

    assert _ending(run) == (RunStatus.CANCELLED, None)
    assert _stop_job_open(run)
    assert len(fake.created) == LAUNCH_ATTEMPTS + 1


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
async def test_cancelled_launch_with_a_lost_reply_leaves_its_outputs_to_the_stop(
    db: Session, run_world: RunWorld
) -> None:
    run = _claimed_run(db, run_world)
    # As the send leaves it, ahead of the launch whose reply is lost.
    sent = run_dir(project_dir(run_world.project), run.id)
    sent.mkdir(parents=True)
    (sent / "sent.json").write_text("{}")
    fake = _OutageBackend([DOWN], _user_cancel(run.id), shares_storage=False)
    install_fake_backend(fake)

    await _execute(run)

    assert _ending(run) == (RunStatus.CANCELLED, None)
    # The job may still be writing, so nothing is fetched before its stop.
    assert fake.deliveries == []
    assert _stop_job_open(run)
    with new_session() as session:
        assert session.get(Run, run.id).delivery == RunDelivery.PENDING
        assert queue.open_job(session, "delivery", run.id) is not None


@pytest.mark.usefixtures("private_bucket")
async def test_cancelled_launch_with_a_lost_reply_settles_its_proposal(
    db: Session, run_world: RunWorld
) -> None:
    run = _claimed_run(db, run_world)
    fake = _OutageBackend([DOWN], _user_cancel(run.id), shares_storage=False)
    install_fake_backend(fake)

    await _execute(run)

    assert _ending(run) == (RunStatus.CANCELLED, None)
    assert [job_id for job_id, _ in fake.deliveries] == [str(run.id)]
