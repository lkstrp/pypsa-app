"""How a run ended: its errors, ending, phase and outcome, and their classification."""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum, auto
from typing import TYPE_CHECKING

from pypsa_app.backend.errors import DomainError, NotFoundError, UnavailableError
from pypsa_app.backend.models import RunStatus
from pypsa_app.backend.services.runs.status import (
    REASON_ADOPTION_FAILED,
    REASON_BACKEND_UNREACHABLE,
    REASON_COMMIT_FAILED,
    REASON_GIT_UNREADABLE,
    REASON_JOB_UNKNOWN,
    REASON_NONZERO_EXIT,
    REASON_PREPARATION_FAILED,
    REASON_PROCESS_DIED,
    REASON_SUBMIT_FAILED,
)
from pypsa_app.backend.workdir.git import ProjectFileError
from pypsa_app.worker.jobs._stopping import WorkerStopping

if TYPE_CHECKING:
    from pypsa_app.worker.jobs.run._monitor import MonitorResult


class WorkflowFailedError(RuntimeError):
    """The run ended FAILED or CRASHED, so the job body fails with it."""


class PreparationError(RuntimeError):
    """The workflow checkout could not be brought into a runnable state."""


class GitUnreadableError(PreparationError):
    """The project has a `.git` that cannot be read."""


class CommitFailedError(PreparationError):
    """The project's pending changes could not be committed ahead of a launch.

    `reason` names the file the user has to change, when that is what failed it.
    """

    def __init__(self, cause: Exception) -> None:
        refused = isinstance(cause, ProjectFileError)
        self.reason = cause.detail if refused else REASON_COMMIT_FAILED
        super().__init__(self.reason)


class _BackendUnreachableError(RuntimeError):
    """Too many consecutive transient errors polling the compute backend."""


class _SettledElsewhereError(RuntimeError):
    """Another writer settled the row before or during launch."""


class _CancelledMaybeLiveError(_SettledElsewhereError):
    """The job carries the cancel flag and the backend may hold a live job."""


class _CancelledBeforeCreateError(RuntimeError):
    """The job carries the cancel flag and the backend never created anything."""


class _Ending(Enum):
    """How an ending is carried out."""

    SETTLE = auto()
    # The worker is stopping, so no cancel, output settling or terminal write and the
    # job stays live for the adopter.
    SKIP_RELEASED = auto()
    # Nobody adopts a stopping worker's settled or gone row, so its job is stopped
    # without output settling or a terminal write.
    STOP_ONLY = auto()
    # A fresh run settled before launch created anything to stop or settle.
    SKIP_NOTHING_CREATED = auto()


class _Phase(Enum):
    """How far the run got, which decides what an exception means."""

    PREPARE = auto()  # prepare, the pre-launch settled check
    LAUNCH = auto()  # from just before `launch`: a job may exist and be live
    MONITOR = auto()


@dataclass(frozen=True)
class _Outcome:
    """How the run ends, computed once and carried out by `_epilogue`."""

    status: RunStatus  # target of the run's one terminal transition
    exit_code: int | None = None
    reason: str | None = None
    stop_job: bool = (
        False  # the job may still be live, so cancel it before its outputs settle
    )
    from_job: bool = False  # backend-reported, so `started_at` is backfilled
    ending: _Ending = _Ending.SETTLE
    reraise: bool = False  # the caught exception propagates once the row is settled
    # A push could have happened (a fresh run reached `launch`, or the job was
    # adopted), so its outputs are settled.
    settle_outputs: bool = True
    # Set only for a job-reported ending.
    telemetry_missing: bool | None = None

    @classmethod
    def for_job(cls, result: MonitorResult) -> _Outcome:
        """Return the outcome for a job that has exited.

        Also for one that a stop request gave up on, without the job confirmed down,
        which then still needs a stop.
        """
        if result.cancel_requested:
            return cls(RunStatus.CANCELLED, stop_job=result.needs_stop)
        status = result.status
        missing = result.events_seen == 0 or result.schema_mismatch
        if status.exit_code == 0:
            return cls(
                RunStatus.COMPLETED,
                exit_code=0,
                from_job=True,
                telemetry_missing=missing,
                stop_job=result.needs_stop,
            )
        if status.exit_code is not None:
            reason = status.reason or REASON_NONZERO_EXIT.format(code=status.exit_code)
            return cls(
                RunStatus.FAILED,
                exit_code=status.exit_code,
                reason=reason,
                from_job=True,
                telemetry_missing=missing,
                stop_job=result.needs_stop,
            )
        return cls(
            RunStatus.FAILED,
            reason=REASON_PROCESS_DIED,
            from_job=True,
            telemetry_missing=missing,
            stop_job=result.needs_stop,
        )


def _outcome_for(exc: BaseException, *, phase: _Phase, adoption: bool) -> _Outcome:
    """Return the ending an exception at `phase` means, and whether it is re-raised.

    `_SettledElsewhereError`, `_CancelledBeforeCreateError`, `NotFoundError` and
    `_BackendUnreachableError` settle the run and everything else re-raises.
    """
    swallowed = isinstance(
        exc,
        (
            _SettledElsewhereError,
            _CancelledBeforeCreateError,
            NotFoundError,
            _BackendUnreachableError,
        ),
    )
    pushable = phase in (_Phase.LAUNCH, _Phase.MONITOR) and not isinstance(
        exc, _CancelledBeforeCreateError
    )
    return replace(
        _ending_for(exc, phase=phase, adoption=adoption),
        reraise=not swallowed,
        settle_outputs=pushable,
    )


def _ending_for(  # noqa: PLR0911 one flat mapping table, one return per ending
    exc: BaseException, *, phase: _Phase, adoption: bool
) -> _Outcome:
    """Return the status, reason and cleanup an exception at `phase` means.

    `WorkerStopping` leaves everything as it is, and any other non-`Exception` is
    CANCELLED.
    """
    if isinstance(exc, WorkerStopping):
        return _Outcome(RunStatus.CANCELLED, ending=_Ending.SKIP_RELEASED)
    may_be_live = phase in (_Phase.LAUNCH, _Phase.MONITOR)
    if isinstance(exc, _CancelledBeforeCreateError):
        return _Outcome(RunStatus.CANCELLED)
    if isinstance(exc, _SettledElsewhereError):
        if may_be_live:
            return _Outcome(RunStatus.CANCELLED, stop_job=True)
        return _Outcome(RunStatus.CANCELLED, ending=_Ending.SKIP_NOTHING_CREATED)
    if isinstance(exc, NotFoundError):
        # A missing control file can read as unknown, so the stop is confirmed by id.
        return _Outcome(
            RunStatus.CRASHED, reason=REASON_JOB_UNKNOWN, stop_job=may_be_live
        )
    if isinstance(exc, _BackendUnreachableError):
        # The epilogue cancels before it stamps, so a host still down leaves no cutoff.
        return _Outcome(
            RunStatus.CRASHED, reason=REASON_BACKEND_UNREACHABLE, stop_job=True
        )
    stop_job = may_be_live
    if not isinstance(exc, Exception):
        return _Outcome(RunStatus.CANCELLED, stop_job=stop_job)
    if isinstance(exc, GitUnreadableError):
        return _Outcome(
            RunStatus.FAILED, reason=REASON_GIT_UNREADABLE, stop_job=stop_job
        )
    if isinstance(exc, CommitFailedError):
        return _Outcome(RunStatus.FAILED, reason=exc.reason, stop_job=stop_job)
    if isinstance(exc, PreparationError) or phase is _Phase.PREPARE:
        return _Outcome(RunStatus.FAILED, reason=REASON_PREPARATION_FAILED)
    if adoption:
        return _Outcome(
            RunStatus.FAILED, reason=REASON_ADOPTION_FAILED, stop_job=stop_job
        )
    if isinstance(exc, DomainError) and not isinstance(exc, UnavailableError):
        # An unavailable detail may carry paths, so only the other kinds' details
        # become the reason.
        return _Outcome(RunStatus.FAILED, reason=exc.detail, stop_job=stop_job)
    return _Outcome(RunStatus.FAILED, reason=REASON_SUBMIT_FAILED, stop_job=stop_job)
