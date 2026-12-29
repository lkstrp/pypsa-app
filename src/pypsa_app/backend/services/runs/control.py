"""Cancel and delete for a run.

``cancel_run`` flags a held run or settles the row, so the response never waits on a
cluster. ``settle_and_stop`` ends a run no worker watches and enqueues a durable
``stop`` job in the same transaction, which the worker retries until the backend
confirms.
``stop_job`` is the inline best-effort stop that boot alone awaits, for runs orphaned on
a retired backend.
"""

from __future__ import annotations

import contextlib
import logging
from datetime import timedelta
from typing import TYPE_CHECKING, NamedTuple

from starlette.concurrency import run_in_threadpool

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import ForbiddenError, NotFoundError, UnavailableError
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import (
    ComputeBackendRow,
    ProjectRole,
    Run,
    RunDelivery,
    RunStatus,
    RunTransfer,
)
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.boards.rows import drop_board
from pypsa_app.backend.services.runs import console
from pypsa_app.backend.services.runs.compute.resolve import resolve_backend
from pypsa_app.backend.services.runs.delivery import drop_records, folder_ready
from pypsa_app.backend.services.runs.status import TERMINAL_STATUSES, transition
from pypsa_app.backend.workdir.paths import project_dir

if TYPE_CHECKING:
    import uuid
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import User
    from pypsa_app.backend.services.access.policy import Access

logger = logging.getLogger(__name__)

_DELETE_STOP_DELAY = timedelta(seconds=30)
"""Hold on a deleted run's ``stop`` job, so the inline delete normally ends first.

A stop overlapping the delete could write its marker back into the removed directory.
"""


async def stop_job(run_id: uuid.UUID, *, retired: bool = False) -> None:
    """Ask the run's compute backend to cancel and stop its job.

    This is best-effort and never raises, a no-op when the row, project or backend row
    is gone or unusable.

    Boot alone awaits it, every other path hands over through `settle_and_stop`.

    ``retired`` reaches a run on an inactive row, which `resolve_backend` and the
    ``stop`` job refuse otherwise, though the backend may still hold its job.
    """
    try:
        with new_session() as db:
            run = db.get(Run, run_id)
            if run is None or run.project is None or run.backend is None:
                return
            backend = resolve_backend(run.backend, include_inactive=retired)
            workdir = str(project_dir(run.project))
        try:
            await backend.cancel(str(run_id), workdir)
        finally:
            await backend.stop()
    except NotFoundError:
        logger.debug("No job to stop for run %s", run_id)
    except Exception:
        logger.warning("Backend cancel failed for run %s", run_id, exc_info=True)


async def _backend_delete(run_id: uuid.UUID, target: _Target | None) -> None:
    """Ask the run's compute backend to remove its job.

    A job already gone counts as removed and a backend that no longer resolves is
    skipped, since no retry could reach it.

    Raises:
        UnavailableError: The backend could not remove the job.
    """
    if target is None:
        return
    try:
        backend = resolve_backend(target.backend)
    except Exception:
        logger.warning("No backend to delete run %s from", run_id, exc_info=True)
        return
    try:
        try:
            await backend.delete(str(run_id), target.workdir)
        finally:
            await backend.stop()
    except NotFoundError:
        logger.debug("No job to delete for run %s", run_id)
    except Exception as exc:
        logger.warning("Backend delete failed for run %s", run_id, exc_info=True)
        msg = "the compute backend could not remove the run's job, try again"
        raise UnavailableError(msg) from exc


async def _best_effort_backend_delete(
    run_id: uuid.UUID, target: _Target | None
) -> None:
    """`_backend_delete`, swallowing a failure it already logged."""
    with contextlib.suppress(UnavailableError):
        await _backend_delete(run_id, target)


class _Target(NamedTuple):
    backend: ComputeBackendRow
    workdir: str


class CancelOutcome(NamedTuple):
    # False when the worker holds the run and settles the row itself.
    settled: bool


def settle_and_stop(
    db: Session,
    run_id: uuid.UUID,
    to: RunStatus,
    *,
    reason: str | None = None,
    only_from: RunStatus | None = None,
    stop_delay: timedelta | None = None,
) -> bool:
    """Settle a run no worker will settle and hand its backend job to a ``stop`` job.

    Return whether the transition won, a lost one enqueues nothing. The caller commits,
    so the status and the stop land together. ``stop_delay`` holds a new stop job back.
    """
    won = transition(db, run_id, to, reason=reason, only_from=only_from)
    if won:
        _queue_delivery(db, run_id)
        # ``wake`` reuses an open stop job, so a repeated settle adds none.
        queue.enqueue(
            db,
            "stop",
            run_id,
            group_key=f"run:{run_id}",
            wake=True,
            delay=stop_delay,
        )
    return won


def _queue_delivery(db: Session, run_id: uuid.UUID) -> None:
    """Leave a folder run's files to the `delivery` job, no new run starting before."""
    run = db.get(Run, run_id, populate_existing=True)
    if (
        run is None
        or run.transfer is not RunTransfer.RSYNC
        or run.delivery != RunDelivery.NONE
    ):
        return
    run.delivery = RunDelivery.PENDING
    queue.enqueue(db, "delivery", run_id, group_key=f"project:{run.project_id}")


def cancel_run(db: Session, access: Access, run: Run) -> CancelOutcome | None:
    """Cancel a run, None when the row was already terminal.

    A run whose job a worker holds only gets the cancel flag and the worker settles it,
    any other run goes through `settle_and_stop`.
    """
    require(access, ProjectRole.EDITOR)
    target = queue.request_cancel(db, "run", run.id)
    if target.held:
        db.commit()
        return CancelOutcome(settled=False)
    won = settle_and_stop(db, run.id, RunStatus.CANCELLED)
    db.commit()
    if not won:
        return None
    return CancelOutcome(settled=True)


def cancel_and_follow_up(db: Session, access: Access, run: Run) -> MessageResponse:
    """Cancel the run and say whether it settled, was already done or is pending."""
    outcome = cancel_run(db, access, run)
    if outcome is None:
        return MessageResponse(message="Run already finished")
    if not outcome.settled:
        return MessageResponse(message="Run cancellation requested")
    return MessageResponse(message="Run cancelled")


def cancel_session_run(
    db: Session, access: Access, run: Run, session_id: uuid.UUID
) -> CancelOutcome | None:
    """Cancel a run only if this assistant session dispatched it."""
    require(access, ProjectRole.EDITOR)
    if run.agent_session_id != session_id:
        msg = (
            f"run {run.id} was not started by this session; "
            "the user must cancel it from the run page"
        )
        raise ForbiddenError(msg)
    return cancel_run(db, access, run)


def _settle_for_delete(db: Session, run: Run) -> _Target | None:
    """Return the DB half before the backend call.

    It settles an active run CANCELLED, which also hands its job to a delayed ``stop``
    job, revokes its store token and loads the backend and workdir.

    The token goes first, so a row kept for a retried delete grants no store writes.
    """
    if run.status not in TERMINAL_STATUSES:
        settle_and_stop(db, run.id, RunStatus.CANCELLED, stop_delay=_DELETE_STOP_DELAY)
        db.commit()
    if run.store_token_hash is not None:
        run.store_token_hash = None
        db.commit()
    if run.project is None or run.backend is None:
        return None
    return _Target(run.backend, str(project_dir(run.project)))


def _remove_row(db: Session, run: Run) -> None:
    run_id = run.id
    workdir = None if run.project is None else project_dir(run.project)
    drop_board(db, run.project_id, "compare", str(run_id))
    db.delete(run)
    db.commit()
    if workdir is not None:
        _drop_transfer(run_id, workdir)


def _drop_transfer(run_id: uuid.UUID, workdir: Path) -> None:
    """Remove what a cluster run still had to deliver, its row being gone."""
    try:
        if folder_ready(workdir):
            drop_records(workdir, run_id)
    except OSError:
        logger.warning("Fetched files of run %s left behind", run_id, exc_info=True)


async def release_run(db: Session, run: Run) -> None:
    """Settle an active run CANCELLED, remove its job and logs.

    The job removal is best-effort, so a project delete goes ahead whatever the backend
    answers. Once the project's rows are gone, the run's ``stop`` job closes without
    stopping anything.
    """
    target = await run_in_threadpool(_settle_for_delete, db, run)
    run_id = run.id

    await _best_effort_backend_delete(run_id, target)
    await run_in_threadpool(console.delete, run_id)


async def _delete_run(db: Session, run: Run, *, force: bool) -> MessageResponse:
    """Settle the run, remove its job, logs and row.

    When the backend cannot remove the job, the ``stop`` job of a run that was active
    keeps retrying the cancel. The row and logs stay until a second delete removes
    them. ``force`` removes the row regardless. An active run is settled CANCELLED
    either way.
    """
    target = await run_in_threadpool(_settle_for_delete, db, run)
    run_id = run.id
    try:
        await _backend_delete(run_id, target)
    except UnavailableError:
        if not force:
            raise
        logger.warning("Removing run %s with its job left behind", run_id)
    await run_in_threadpool(console.delete, run_id)
    await run_in_threadpool(_remove_row, db, run)
    return MessageResponse(message="Run removed")


async def delete_run(db: Session, access: Access, run: Run) -> MessageResponse:
    """Run `_delete_run` for an editor of the run's project.

    It is refused while the backend cannot remove the job.
    """
    require(access, ProjectRole.EDITOR)
    return await _delete_run(db, run, force=False)


async def admin_delete_run(db: Session, admin: User, run: Run) -> MessageResponse:
    """Delete any run on an admin's behalf.

    This works even when its backend cannot remove the job; the route's access ladder
    audited it.
    """
    run_id = run.id
    response = await _delete_run(db, run, force=True)
    logger.info("Run deleted by admin: %s by %s", run_id, admin.username)
    return response


__all__ = [
    "CancelOutcome",
    "admin_delete_run",
    "cancel_and_follow_up",
    "cancel_run",
    "cancel_session_run",
    "delete_run",
    "release_run",
    "settle_and_stop",
    "stop_job",
]
