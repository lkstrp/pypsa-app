"""Run status writes: the guarded ``transition`` and backend status application.

``transition`` is the one writer of an existing row's status, a guarded conditional
UPDATE so exactly one writer wins. A terminal status also closes
the run's open ``jobs`` row and queues a ``settle`` job for a bundle run, unless the
caller defers it to the job that later brings the run's files to the hub.
``apply_backend_status`` copies the backend's git fields and moves QUEUED to RUNNING
through it, and never writes a terminal.
"""

import uuid
from datetime import timedelta
from typing import TYPE_CHECKING

from sqlalchemy import and_, func, update
from sqlalchemy.orm import Session

from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import Run, RunStatus, utcnow
from runner import JobStatusResponse

if TYPE_CHECKING:
    from sqlalchemy.sql.elements import ColumnElement

# Statuses where a run is finished: polling stops, resumes fire.
TERMINAL_STATUSES = frozenset(
    {
        RunStatus.COMPLETED,
        RunStatus.FAILED,
        RunStatus.CANCELLED,
        RunStatus.CRASHED,
    }
)

ARCHIVE_LOG_DELAY = timedelta(seconds=60)
"""Margin beyond the run's grace so the worker's last append lands first."""

# Client-facing reasons for forced terminals, shown as-is so they carry no paths.
REASON_BUDGET = "Budget exhausted: the wallet balance went below zero"
REASON_TIMED_OUT = "The run exceeded the maximum allowed duration and was stopped"
REASON_WORKER_LOST = "The worker executing the run stopped responding"
REASON_PREPARATION_FAILED = "The workflow directory could not be prepared"
REASON_GIT_UNREADABLE = (
    "The project's git state could not be read, its .git folder is damaged"
)
REASON_WORKDIR_UNAVAILABLE = (
    "The project files could not be restored from the store, try again later"
)
REASON_COMMIT_FAILED = "The project's changes could not be committed, try again later"
REASON_NONZERO_EXIT = "snakemake exited with code {code}"
REASON_PROCESS_DIED = "The snakemake process ended without reporting an exit code"
REASON_JOB_UNKNOWN = "The execution backend no longer knows the job"
REASON_ACCESS_LOST = (
    "The user who started the run no longer has access to the project or the backend"
)
REASON_ADOPTION_FAILED = "Monitoring could not be resumed after the run was re-adopted"
REASON_BACKEND_UNREACHABLE = "The execution backend stopped answering status polls"
REASON_SUBMIT_FAILED = "Submitting the job to the execution backend failed"
REASON_LOCAL_BACKEND_OFF = (
    "The local run backend was turned off (PYPSA_APP_RUNS_LOCAL_ENABLED=false or "
    "PYPSA_APP_RUNS_EXEC_RUNTIME=disabled) while this run was active"
)


# --- backend status application ---------------------------------------------


def transition(  # noqa: PLR0913 every terminal writer shares this one guarded write
    db: Session,
    run_id: uuid.UUID,
    to: RunStatus,
    *,
    reason: str | None = None,
    exit_code: int | None = None,
    only_from: RunStatus | None = None,
    backfill_started: bool = False,
    settle: bool = True,
) -> bool:
    """Move a run to RUNNING or a terminal status, if the guard still holds.

    The guard depends on the target: RUNNING only from QUEUED, a terminal only
    from a non-terminal status. ``only_from`` narrows it further to one source
    status. True when the guard matched, so this writer won. Never commits.
    Reason and exit code are written as given, None included. Refreshes the
    caller's ``Run`` either way.

    ``started_at`` is stamped when moving to RUNNING. A terminal write leaves
    it alone unless ``backfill_started`` is set, which only a backend report
    does: the job genuinely ran, even if no RUNNING tick saw it.

    A won terminal queues a study run's ``settle`` job unless ``settle`` is False,
    which leaves it to the caller's own job. It also queues the run's ``archive_log``
    job, held back by ``ARCHIVE_LOG_DELAY``, unless one is already open.

    The QUEUED insert in `dispatch.py` is the only status write outside this one.
    """
    if to is RunStatus.QUEUED:
        msg = "transition() never moves a run to QUEUED"
        raise ValueError(msg)
    now = utcnow()
    values: dict[str, object] = {"status": to}
    if to is RunStatus.RUNNING or backfill_started:
        values["started_at"] = func.coalesce(Run.started_at, now)
    guard: ColumnElement[bool]
    if to in TERMINAL_STATUSES:
        guard = Run.status.not_in(TERMINAL_STATUSES)
        values |= {
            "completed_at": now,
            "exit_code": exit_code,
            "status_reason": reason,
        }
    else:
        guard = Run.status == RunStatus.QUEUED
    if only_from is not None:
        guard = and_(guard, Run.status == only_from)
    # Autoflush is off, so push pending changes before the UPDATE.
    db.flush()
    row = db.execute(
        update(Run)
        .where(Run.id == run_id, guard)
        .values(**values)
        .returning(Run.study_id)
        .execution_options(synchronize_session=False)
    ).first()
    instance = db.identity_map.get(db.identity_key(Run, run_id))
    if instance is not None:
        db.refresh(instance)
    if row is None:
        return False
    if to in TERMINAL_STATUSES:
        queue.mark_done(db, "run", run_id)
        if settle and row[0] is not None:
            queue.enqueue(db, "settle", run_id, group_key=f"run:{run_id}")
        if queue.open_job(db, "archive_log", run_id) is None:
            queue.enqueue(
                db,
                "archive_log",
                run_id,
                group_key=f"run:{run_id}",
                delay=ARCHIVE_LOG_DELAY,
            )
    return True


def apply_backend_status(db: Session, run: Run, status: JobStatusResponse) -> None:
    """Apply a backend ``JobStatusResponse`` onto a Run row, never writing a terminal.

    Copies the commit and moves QUEUED to RUNNING on a ``running`` or ``exited``
    report. The caller commits.
    """
    if status.git_sha is not None:
        run.git_sha = status.git_sha

    if status.state in ("running", "exited") and run.status is RunStatus.QUEUED:
        transition(db, run.id, RunStatus.RUNNING)
        return
    db.flush()


__all__ = [
    "REASON_ACCESS_LOST",
    "REASON_ADOPTION_FAILED",
    "REASON_BACKEND_UNREACHABLE",
    "REASON_BUDGET",
    "REASON_COMMIT_FAILED",
    "REASON_GIT_UNREADABLE",
    "REASON_JOB_UNKNOWN",
    "REASON_NONZERO_EXIT",
    "REASON_PREPARATION_FAILED",
    "REASON_PROCESS_DIED",
    "REASON_SUBMIT_FAILED",
    "REASON_TIMED_OUT",
    "REASON_WORKDIR_UNAVAILABLE",
    "REASON_WORKER_LOST",
    "TERMINAL_STATUSES",
    "apply_backend_status",
    "transition",
]
