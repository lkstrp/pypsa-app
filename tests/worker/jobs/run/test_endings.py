"""How a run ends, as tables over `_outcome_for` and `_Outcome.for_job`.

Each row states one ending as input and the whole expected `_Outcome`, so a changed
ending fails one named row and a new outcome field fails the guard until every row
decides it.
"""

from __future__ import annotations

import dataclasses
import inspect

import pytest

from pypsa_app.backend.errors import (
    ConflictError,
    NotFoundError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.models import RunStatus
from pypsa_app.backend.services.runs.status import (
    REASON_ADOPTION_FAILED,
    REASON_BACKEND_UNREACHABLE,
    REASON_JOB_UNKNOWN,
    REASON_NONZERO_EXIT,
    REASON_PREPARATION_FAILED,
    REASON_PROCESS_DIED,
    REASON_SUBMIT_FAILED,
)
from pypsa_app.worker.jobs._stopping import WorkerStopping
from pypsa_app.worker.jobs.run import _outcome as run_job
from pypsa_app.worker.jobs.run._monitor import MonitorResult
from pypsa_app.worker.jobs.run._outcome import (
    PreparationError,
    _BackendUnreachableError,
    _CancelledBeforeCreateError,
    _CancelledMaybeLiveError,
    _Ending,
    _Outcome,
    _Phase,
    _SettledElsewhereError,
)
from runner._models import JobStatusResponse

SETTLE = _Ending.SETTLE
SKIP_RELEASED = _Ending.SKIP_RELEASED
SKIP_NOTHING_CREATED = _Ending.SKIP_NOTHING_CREATED

CANCELLED = RunStatus.CANCELLED
COMPLETED = RunStatus.COMPLETED
CRASHED = RunStatus.CRASHED
FAILED = RunStatus.FAILED

# The four reachable contexts as (phase, adoption): adoption always resumes in monitor.
P = (_Phase.PREPARE, False)
L = (_Phase.LAUNCH, False)
M = (_Phase.MONITOR, False)
A = (_Phase.MONITOR, True)


class _Interrupt(BaseException):
    """A non-`Exception` that is not `WorkerStopping`."""


def _expect(
    *,
    status: RunStatus,
    exit_code: int | None,
    reason: str | None,
    stop_job: bool,
    from_job: bool,
    ending: _Ending,
    reraise: bool,
    settle_outputs: bool,
    telemetry_missing: bool | None,
) -> _Outcome:
    return _Outcome(
        status=status,
        exit_code=exit_code,
        reason=reason,
        stop_job=stop_job,
        from_job=from_job,
        ending=ending,
        reraise=reraise,
        settle_outputs=settle_outputs,
        telemetry_missing=telemetry_missing,
    )


def _raised(
    *,
    status: RunStatus,
    reason: str | None,
    stop_job: bool,
    ending: _Ending,
    reraise: bool,
    settle_outputs: bool,
) -> _Outcome:
    return _expect(
        status=status,
        exit_code=None,
        reason=reason,
        stop_job=stop_job,
        from_job=False,
        ending=ending,
        reraise=reraise,
        settle_outputs=settle_outputs,
        telemetry_missing=None,
    )


def test_expect_names_every_outcome_field() -> None:
    fields = {f.name for f in dataclasses.fields(_Outcome)}
    assert fields == set(inspect.signature(_expect).parameters)


EXCEPTION_ROWS = [
    # WorkerStopping: released for the adopter, never written.
    pytest.param(
        WorkerStopping(),
        P,
        _raised(
            status=CANCELLED,
            reason=None,
            stop_job=False,
            ending=SKIP_RELEASED,
            reraise=True,
            settle_outputs=False,
        ),
        id="stopping-P",
    ),
    pytest.param(
        WorkerStopping(),
        L,
        _raised(
            status=CANCELLED,
            reason=None,
            stop_job=False,
            ending=SKIP_RELEASED,
            reraise=True,
            settle_outputs=True,
        ),
        id="stopping-L",
    ),
    pytest.param(
        WorkerStopping(),
        M,
        _raised(
            status=CANCELLED,
            reason=None,
            stop_job=False,
            ending=SKIP_RELEASED,
            reraise=True,
            settle_outputs=True,
        ),
        id="stopping-M",
    ),
    pytest.param(
        WorkerStopping(),
        A,
        _raised(
            status=CANCELLED,
            reason=None,
            stop_job=False,
            ending=SKIP_RELEASED,
            reraise=True,
            settle_outputs=True,
        ),
        id="stopping-A",
    ),
    # Cancelled before create: nothing to stop or settle.
    pytest.param(
        _CancelledBeforeCreateError(),
        P,
        _raised(
            status=CANCELLED,
            reason=None,
            stop_job=False,
            ending=SETTLE,
            reraise=False,
            settle_outputs=False,
        ),
        id="cancelled-before-create-P",
    ),
    pytest.param(
        _CancelledBeforeCreateError(),
        L,
        _raised(
            status=CANCELLED,
            reason=None,
            stop_job=False,
            ending=SETTLE,
            reraise=False,
            settle_outputs=False,
        ),
        id="cancelled-before-create-L",
    ),
    pytest.param(
        _CancelledBeforeCreateError(),
        M,
        _raised(
            status=CANCELLED,
            reason=None,
            stop_job=False,
            ending=SETTLE,
            reraise=False,
            settle_outputs=False,
        ),
        id="cancelled-before-create-M",
    ),
    pytest.param(
        _CancelledBeforeCreateError(),
        A,
        _raised(
            status=CANCELLED,
            reason=None,
            stop_job=False,
            ending=SETTLE,
            reraise=False,
            settle_outputs=False,
        ),
        id="cancelled-before-create-A",
    ),
    # Settled elsewhere: skipped before launch, a possibly live job stopped after.
    pytest.param(
        _SettledElsewhereError(),
        P,
        _raised(
            status=CANCELLED,
            reason=None,
            stop_job=False,
            ending=SKIP_NOTHING_CREATED,
            reraise=False,
            settle_outputs=False,
        ),
        id="settled-elsewhere-P",
    ),
    pytest.param(
        _SettledElsewhereError(),
        L,
        _raised(
            status=CANCELLED,
            reason=None,
            stop_job=True,
            ending=SETTLE,
            reraise=False,
            settle_outputs=True,
        ),
        id="settled-elsewhere-L",
    ),
    pytest.param(
        _SettledElsewhereError(),
        M,
        _raised(
            status=CANCELLED,
            reason=None,
            stop_job=True,
            ending=SETTLE,
            reraise=False,
            settle_outputs=True,
        ),
        id="settled-elsewhere-M",
    ),
    pytest.param(
        _SettledElsewhereError(),
        A,
        _raised(
            status=CANCELLED,
            reason=None,
            stop_job=True,
            ending=SETTLE,
            reraise=False,
            settle_outputs=True,
        ),
        id="settled-elsewhere-A",
    ),
    # Cancelled with a job possibly live, which is stopped and its outputs settled.
    pytest.param(
        _CancelledMaybeLiveError(),
        L,
        _raised(
            status=CANCELLED,
            reason=None,
            stop_job=True,
            ending=SETTLE,
            reraise=False,
            settle_outputs=True,
        ),
        id="cancelled-maybe-live-L",
    ),
    pytest.param(
        _CancelledMaybeLiveError(),
        M,
        _raised(
            status=CANCELLED,
            reason=None,
            stop_job=True,
            ending=SETTLE,
            reraise=False,
            settle_outputs=True,
        ),
        id="cancelled-maybe-live-M",
    ),
    pytest.param(
        _CancelledMaybeLiveError(),
        A,
        _raised(
            status=CANCELLED,
            reason=None,
            stop_job=True,
            ending=SETTLE,
            reraise=False,
            settle_outputs=True,
        ),
        id="cancelled-maybe-live-A",
    ),
    # Job unknown to the backend.
    pytest.param(
        NotFoundError("gone"),
        P,
        _raised(
            status=CRASHED,
            reason=REASON_JOB_UNKNOWN,
            stop_job=False,
            ending=SETTLE,
            reraise=False,
            settle_outputs=False,
        ),
        id="job-unknown-P",
    ),
    pytest.param(
        NotFoundError("gone"),
        L,
        _raised(
            status=CRASHED,
            reason=REASON_JOB_UNKNOWN,
            stop_job=False,
            ending=SETTLE,
            reraise=False,
            settle_outputs=True,
        ),
        id="job-unknown-L",
    ),
    pytest.param(
        NotFoundError("gone"),
        M,
        _raised(
            status=CRASHED,
            reason=REASON_JOB_UNKNOWN,
            stop_job=False,
            ending=SETTLE,
            reraise=False,
            settle_outputs=True,
        ),
        id="job-unknown-M",
    ),
    pytest.param(
        NotFoundError("gone"),
        A,
        _raised(
            status=CRASHED,
            reason=REASON_JOB_UNKNOWN,
            stop_job=False,
            ending=SETTLE,
            reraise=False,
            settle_outputs=True,
        ),
        id="job-unknown-A",
    ),
    # Backend unreachable: stop_job in every context, prepare included.
    pytest.param(
        _BackendUnreachableError(),
        P,
        _raised(
            status=CRASHED,
            reason=REASON_BACKEND_UNREACHABLE,
            stop_job=True,
            ending=SETTLE,
            reraise=False,
            settle_outputs=False,
        ),
        id="backend-unreachable-P",
    ),
    pytest.param(
        _BackendUnreachableError(),
        L,
        _raised(
            status=CRASHED,
            reason=REASON_BACKEND_UNREACHABLE,
            stop_job=True,
            ending=SETTLE,
            reraise=False,
            settle_outputs=True,
        ),
        id="backend-unreachable-L",
    ),
    pytest.param(
        _BackendUnreachableError(),
        M,
        _raised(
            status=CRASHED,
            reason=REASON_BACKEND_UNREACHABLE,
            stop_job=True,
            ending=SETTLE,
            reraise=False,
            settle_outputs=True,
        ),
        id="backend-unreachable-M",
    ),
    pytest.param(
        _BackendUnreachableError(),
        A,
        _raised(
            status=CRASHED,
            reason=REASON_BACKEND_UNREACHABLE,
            stop_job=True,
            ending=SETTLE,
            reraise=False,
            settle_outputs=True,
        ),
        id="backend-unreachable-A",
    ),
    # Any other non-Exception.
    pytest.param(
        _Interrupt(),
        P,
        _raised(
            status=CANCELLED,
            reason=None,
            stop_job=False,
            ending=SETTLE,
            reraise=True,
            settle_outputs=False,
        ),
        id="interrupt-P",
    ),
    pytest.param(
        _Interrupt(),
        L,
        _raised(
            status=CANCELLED,
            reason=None,
            stop_job=True,
            ending=SETTLE,
            reraise=True,
            settle_outputs=True,
        ),
        id="interrupt-L",
    ),
    pytest.param(
        _Interrupt(),
        M,
        _raised(
            status=CANCELLED,
            reason=None,
            stop_job=True,
            ending=SETTLE,
            reraise=True,
            settle_outputs=True,
        ),
        id="interrupt-M",
    ),
    pytest.param(
        _Interrupt(),
        A,
        _raised(
            status=CANCELLED,
            reason=None,
            stop_job=True,
            ending=SETTLE,
            reraise=True,
            settle_outputs=True,
        ),
        id="interrupt-A",
    ),
    # Preparation error: never stops a job, in any context.
    pytest.param(
        PreparationError("x"),
        P,
        _raised(
            status=FAILED,
            reason=REASON_PREPARATION_FAILED,
            stop_job=False,
            ending=SETTLE,
            reraise=True,
            settle_outputs=False,
        ),
        id="preparation-P",
    ),
    pytest.param(
        PreparationError("x"),
        L,
        _raised(
            status=FAILED,
            reason=REASON_PREPARATION_FAILED,
            stop_job=False,
            ending=SETTLE,
            reraise=True,
            settle_outputs=True,
        ),
        id="preparation-L",
    ),
    pytest.param(
        PreparationError("x"),
        M,
        _raised(
            status=FAILED,
            reason=REASON_PREPARATION_FAILED,
            stop_job=False,
            ending=SETTLE,
            reraise=True,
            settle_outputs=True,
        ),
        id="preparation-M",
    ),
    pytest.param(
        PreparationError("x"),
        A,
        _raised(
            status=FAILED,
            reason=REASON_PREPARATION_FAILED,
            stop_job=False,
            ending=SETTLE,
            reraise=True,
            settle_outputs=True,
        ),
        id="preparation-A",
    ),
    # A domain error's detail becomes the reason of a fresh run past prepare.
    pytest.param(
        ConflictError("conflict detail"),
        P,
        _raised(
            status=FAILED,
            reason=REASON_PREPARATION_FAILED,
            stop_job=False,
            ending=SETTLE,
            reraise=True,
            settle_outputs=False,
        ),
        id="domain-P",
    ),
    pytest.param(
        ConflictError("conflict detail"),
        L,
        _raised(
            status=FAILED,
            reason="conflict detail",
            stop_job=True,
            ending=SETTLE,
            reraise=True,
            settle_outputs=True,
        ),
        id="domain-L",
    ),
    pytest.param(
        UnprocessableError("unprocessable detail"),
        L,
        _raised(
            status=FAILED,
            reason="unprocessable detail",
            stop_job=True,
            ending=SETTLE,
            reraise=True,
            settle_outputs=True,
        ),
        id="domain-unprocessable-L",
    ),
    pytest.param(
        ConflictError("conflict detail"),
        M,
        _raised(
            status=FAILED,
            reason="conflict detail",
            stop_job=True,
            ending=SETTLE,
            reraise=True,
            settle_outputs=True,
        ),
        id="domain-M",
    ),
    pytest.param(
        ConflictError("conflict detail"),
        A,
        _raised(
            status=FAILED,
            reason=REASON_ADOPTION_FAILED,
            stop_job=True,
            ending=SETTLE,
            reraise=True,
            settle_outputs=True,
        ),
        id="domain-A",
    ),
    # An unavailable error's detail may carry paths, so it never becomes the reason.
    pytest.param(
        UnavailableError("/srv/secret/path"),
        P,
        _raised(
            status=FAILED,
            reason=REASON_PREPARATION_FAILED,
            stop_job=False,
            ending=SETTLE,
            reraise=True,
            settle_outputs=False,
        ),
        id="unavailable-P",
    ),
    pytest.param(
        UnavailableError("/srv/secret/path"),
        L,
        _raised(
            status=FAILED,
            reason=REASON_SUBMIT_FAILED,
            stop_job=True,
            ending=SETTLE,
            reraise=True,
            settle_outputs=True,
        ),
        id="unavailable-L",
    ),
    pytest.param(
        UnavailableError("/srv/secret/path"),
        M,
        _raised(
            status=FAILED,
            reason=REASON_SUBMIT_FAILED,
            stop_job=True,
            ending=SETTLE,
            reraise=True,
            settle_outputs=True,
        ),
        id="unavailable-M",
    ),
    pytest.param(
        UnavailableError("/srv/secret/path"),
        A,
        _raised(
            status=FAILED,
            reason=REASON_ADOPTION_FAILED,
            stop_job=True,
            ending=SETTLE,
            reraise=True,
            settle_outputs=True,
        ),
        id="unavailable-A",
    ),
    # A generic error.
    pytest.param(
        RuntimeError("boom"),
        P,
        _raised(
            status=FAILED,
            reason=REASON_PREPARATION_FAILED,
            stop_job=False,
            ending=SETTLE,
            reraise=True,
            settle_outputs=False,
        ),
        id="generic-P",
    ),
    pytest.param(
        RuntimeError("boom"),
        L,
        _raised(
            status=FAILED,
            reason=REASON_SUBMIT_FAILED,
            stop_job=True,
            ending=SETTLE,
            reraise=True,
            settle_outputs=True,
        ),
        id="generic-L",
    ),
    pytest.param(
        RuntimeError("boom"),
        M,
        _raised(
            status=FAILED,
            reason=REASON_SUBMIT_FAILED,
            stop_job=True,
            ending=SETTLE,
            reraise=True,
            settle_outputs=True,
        ),
        id="generic-M",
    ),
    pytest.param(
        RuntimeError("boom"),
        A,
        _raised(
            status=FAILED,
            reason=REASON_ADOPTION_FAILED,
            stop_job=True,
            ending=SETTLE,
            reraise=True,
            settle_outputs=True,
        ),
        id="generic-A",
    ),
]


@pytest.mark.parametrize(
    ("exc", "context", "expected"),
    EXCEPTION_ROWS,
)
def test_outcome_for_an_exception(
    exc: BaseException, context: tuple[_Phase, bool], expected: _Outcome
) -> None:
    phase, adoption = context
    assert run_job._outcome_for(exc, phase=phase, adoption=adoption) == expected


def _result(
    *,
    state: str = "exited",
    exit_code: int | None = None,
    reason: str | None = None,
    events_seen: int = 3,
    schema_mismatch: bool = False,
    cancel_requested: bool = False,
    stop_confirmed: bool = False,
) -> MonitorResult:
    return MonitorResult(
        status=JobStatusResponse(
            job_id="x", state=state, exit_code=exit_code, reason=reason
        ),
        events_seen=events_seen,
        schema_mismatch=schema_mismatch,
        cancel_requested=cancel_requested,
        stop_confirmed=stop_confirmed,
    )


def _reported(
    *,
    status: RunStatus,
    exit_code: int | None,
    reason: str | None,
    stop_job: bool,
    from_job: bool,
    telemetry_missing: bool | None,
) -> _Outcome:
    return _expect(
        status=status,
        exit_code=exit_code,
        reason=reason,
        stop_job=stop_job,
        from_job=from_job,
        ending=SETTLE,
        reraise=False,
        settle_outputs=True,
        telemetry_missing=telemetry_missing,
    )


# A pending stop is a job still running that no cancel confirmed down.
PENDING = {"state": "running", "stop_confirmed": False}
NOT_PENDING = {"state": "exited"}

JOB_ROWS = [
    pytest.param(
        _result(**NOT_PENDING, exit_code=0),
        _reported(
            status=COMPLETED,
            exit_code=0,
            reason=None,
            stop_job=False,
            from_job=True,
            telemetry_missing=False,
        ),
        id="exit-0",
    ),
    pytest.param(
        _result(**NOT_PENDING, exit_code=0, reason="ignored"),
        _reported(
            status=COMPLETED,
            exit_code=0,
            reason=None,
            stop_job=False,
            from_job=True,
            telemetry_missing=False,
        ),
        id="exit-0-backend-reason",
    ),
    pytest.param(
        _result(**PENDING, exit_code=0),
        _reported(
            status=COMPLETED,
            exit_code=0,
            reason=None,
            stop_job=True,
            from_job=True,
            telemetry_missing=False,
        ),
        id="exit-0-pending-stop",
    ),
    pytest.param(
        _result(state="running", stop_confirmed=True, exit_code=0),
        _reported(
            status=COMPLETED,
            exit_code=0,
            reason=None,
            stop_job=False,
            from_job=True,
            telemetry_missing=False,
        ),
        id="exit-0-running-stop-confirmed",
    ),
    pytest.param(
        _result(**NOT_PENDING, exit_code=0, events_seen=0),
        _reported(
            status=COMPLETED,
            exit_code=0,
            reason=None,
            stop_job=False,
            from_job=True,
            telemetry_missing=True,
        ),
        id="exit-0-no-events",
    ),
    pytest.param(
        _result(**NOT_PENDING, exit_code=0, schema_mismatch=True),
        _reported(
            status=COMPLETED,
            exit_code=0,
            reason=None,
            stop_job=False,
            from_job=True,
            telemetry_missing=True,
        ),
        id="exit-0-schema-mismatch",
    ),
    pytest.param(
        _result(**NOT_PENDING, exit_code=2),
        _reported(
            status=FAILED,
            exit_code=2,
            reason=REASON_NONZERO_EXIT.format(code=2),
            stop_job=False,
            from_job=True,
            telemetry_missing=False,
        ),
        id="exit-2",
    ),
    pytest.param(
        _result(**PENDING, exit_code=2),
        _reported(
            status=FAILED,
            exit_code=2,
            reason=REASON_NONZERO_EXIT.format(code=2),
            stop_job=True,
            from_job=True,
            telemetry_missing=False,
        ),
        id="exit-2-pending-stop",
    ),
    pytest.param(
        _result(**NOT_PENDING, exit_code=2, events_seen=0),
        _reported(
            status=FAILED,
            exit_code=2,
            reason=REASON_NONZERO_EXIT.format(code=2),
            stop_job=False,
            from_job=True,
            telemetry_missing=True,
        ),
        id="exit-2-no-events",
    ),
    pytest.param(
        _result(**NOT_PENDING, exit_code=2, schema_mismatch=True),
        _reported(
            status=FAILED,
            exit_code=2,
            reason=REASON_NONZERO_EXIT.format(code=2),
            stop_job=False,
            from_job=True,
            telemetry_missing=True,
        ),
        id="exit-2-schema-mismatch",
    ),
    pytest.param(
        _result(**NOT_PENDING, exit_code=2, reason="OOM killed"),
        _reported(
            status=FAILED,
            exit_code=2,
            reason="OOM killed",
            stop_job=False,
            from_job=True,
            telemetry_missing=False,
        ),
        id="exit-2-backend-reason",
    ),
    pytest.param(
        _result(**PENDING, exit_code=2, reason="OOM killed"),
        _reported(
            status=FAILED,
            exit_code=2,
            reason="OOM killed",
            stop_job=True,
            from_job=True,
            telemetry_missing=False,
        ),
        id="exit-2-backend-reason-pending-stop",
    ),
    pytest.param(
        _result(**NOT_PENDING),
        _reported(
            status=FAILED,
            exit_code=None,
            reason=REASON_PROCESS_DIED,
            stop_job=False,
            from_job=True,
            telemetry_missing=False,
        ),
        id="process-died",
    ),
    pytest.param(
        _result(**PENDING),
        _reported(
            status=FAILED,
            exit_code=None,
            reason=REASON_PROCESS_DIED,
            stop_job=True,
            from_job=True,
            telemetry_missing=False,
        ),
        id="process-died-pending-stop",
    ),
    pytest.param(
        _result(**NOT_PENDING, events_seen=0),
        _reported(
            status=FAILED,
            exit_code=None,
            reason=REASON_PROCESS_DIED,
            stop_job=False,
            from_job=True,
            telemetry_missing=True,
        ),
        id="process-died-no-events",
    ),
    pytest.param(
        _result(**NOT_PENDING, cancel_requested=True),
        _reported(
            status=CANCELLED,
            exit_code=None,
            reason=None,
            stop_job=False,
            from_job=False,
            telemetry_missing=None,
        ),
        id="cancel-requested",
    ),
    pytest.param(
        _result(**PENDING, cancel_requested=True),
        _reported(
            status=CANCELLED,
            exit_code=None,
            reason=None,
            stop_job=True,
            from_job=False,
            telemetry_missing=None,
        ),
        id="cancel-requested-pending-stop",
    ),
    pytest.param(
        _result(**NOT_PENDING, cancel_requested=True, exit_code=0),
        _reported(
            status=CANCELLED,
            exit_code=None,
            reason=None,
            stop_job=False,
            from_job=False,
            telemetry_missing=None,
        ),
        id="cancel-requested-exit-0",
    ),
    pytest.param(
        _result(**PENDING, cancel_requested=True, exit_code=0),
        _reported(
            status=CANCELLED,
            exit_code=None,
            reason=None,
            stop_job=True,
            from_job=False,
            telemetry_missing=None,
        ),
        id="cancel-requested-exit-0-pending-stop",
    ),
]


@pytest.mark.parametrize(
    ("result", "expected"),
    JOB_ROWS,
)
def test_outcome_for_a_job_result(result: MonitorResult, expected: _Outcome) -> None:
    assert _Outcome.for_job(result) == expected
