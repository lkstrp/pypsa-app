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
from pypsa_app.backend.services.metering.compute import meter_spec
from pypsa_app.backend.services.runs import console
from pypsa_app.backend.services.runs.compute.kinds.base import UsageSource
from pypsa_app.backend.services.runs.compute.resolve import resolve_backend
from pypsa_app.backend.services.runs.delivery import drop_records, folder_ready
from pypsa_app.backend.services.runs.status import TERMINAL_STATUSES, transition
from pypsa_app.backend.services.runs.usage import sample_run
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

_SAMPLING_JOBS = ("run", "stop", "meter")
"""The job kinds that still owe a run its final usage sample while open."""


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
            backend = resolve_backend(
                run.backend, run.project_id, include_inactive=retired
            )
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
        # In a thread, since a commit after `target` was built expired the row.
        backend = await run_in_threadpool(
            resolve_backend, target.backend, target.project_id
        )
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
    project_id: uuid.UUID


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
    return _Target(run.backend, str(project_dir(run.project)), run.project_id)


class _SampleSource(NamedTuple):
    # None for a VM-metered run, which is sampled from its row.
    backend: ComputeBackendRow | None
    workdir: str
    project_id: uuid.UUID


def _sample_source(db: Session, run: Run) -> _SampleSource | None:
    """Return what the final sample is read from, None when none is due or possible.

    A run without an open sampling job had its final sample taken, or given up, by
    that job.
    """
    if all(queue.open_job(db, kind, run.id) is None for kind in _SAMPLING_JOBS):
        return None
    if run.backend is None and run.vm_cpus is None:
        logger.warning("The final usage of run %s is lost, its backend is gone", run.id)
        return None
    if (
        run.backend is None
        or meter_spec(run.backend).usage_source is not UsageSource.BACKEND
    ):
        return _SampleSource(None, "", run.project_id)
    if not run.backend.is_active:
        # No retry could reach it.
        logger.warning(
            "The final usage of run %s is lost, its backend is inactive", run.id
        )
        return None
    return _SampleSource(run.backend, str(project_dir(run.project)), run.project_id)


async def _take_final_sample(db: Session, run: Run, *, force: bool) -> None:
    """Meter and commit the run's final usage, when one is still due.

    Raises:
        UnavailableError: The sample failed and `force` is off.
    """
    run_id = run.id
    source = await run_in_threadpool(_sample_source, db, run)
    if source is None:
        return
    backend = None
    try:
        try:
            if source.backend is not None:
                backend = resolve_backend(source.backend, source.project_id)
            taken = await sample_run(
                db, run, backend, source.workdir, final=True, threaded=True
            )
            if taken:
                await run_in_threadpool(db.commit)
        finally:
            if backend is not None:
                await backend.stop()
    except Exception:
        logger.warning(
            "Recording the final usage of run %s failed", run_id, exc_info=True
        )
        taken = False
    if taken:
        return
    await run_in_threadpool(db.rollback)
    if not force:
        msg = "the run's final usage could not be recorded, try again"
        raise UnavailableError(msg)
    logger.warning("Removing run %s with its final usage unrecorded", run_id)


async def _settle_and_sample(db: Session, run: Run, *, force: bool) -> _Target | None:
    """`settle_and_sample`, returning where the run's job is to be removed from."""
    target = await run_in_threadpool(_settle_for_delete, db, run)
    await _take_final_sample(db, run, force=force)
    return target


async def settle_and_sample(db: Session, run: Run, *, force: bool = False) -> None:
    """Settle an active run CANCELLED and take its final usage sample, if one is due.

    Call it before removing anything the run's usage is read from. Commits `db`.
    ``force`` logs a failed sample and goes on.

    Raises:
        UnavailableError: The sample failed. The row and its open job stay, so the job
            meters the run later.
    """
    await _settle_and_sample(db, run, force=force)


def _hold_stop(db: Session, run_id: uuid.UUID) -> None:
    """Renew the ``stop`` job's hold, which the sampling may have used up."""
    queue.hold_back(db, "stop", run_id, _DELETE_STOP_DELAY)
    db.commit()


def _remove_row(db: Session, run_id: uuid.UUID) -> None:
    """Delete the run's row and board, a no-op when an overlapping delete did."""
    run = db.get(Run, run_id, populate_existing=True)
    if run is None:
        return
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

    await run_in_threadpool(_hold_stop, db, run_id)
    await _best_effort_backend_delete(run_id, target)
    await run_in_threadpool(console.delete, run_id)


def _is_closed(db: Session, run: Run) -> bool:
    """Whether nothing of the run is left on its backend that a delete could lose.

    A closed run has ended, has no open job that stops it or records its usage, and has
    no files still to be fetched.
    """
    return (
        run.status in TERMINAL_STATUSES
        and run.delivery is not RunDelivery.PENDING
        and all(queue.open_job(db, kind, run.id) is None for kind in _SAMPLING_JOBS)
    )


async def _delete_run(db: Session, run: Run, *, force: bool) -> MessageResponse:
    """Settle and sample the run, remove its job, logs and row.

    A failed final sample refuses the delete before anything is removed. When the
    backend cannot remove the job, a closed run (`_is_closed`) goes anyway. Any other
    run keeps its row and logs until a second delete removes them, and the ``stop`` job
    of a run that was active keeps retrying the cancel. ``force`` removes the row
    regardless. An active run is settled CANCELLED either way.
    """
    run_id = run.id
    # Read first, since settling changes the status and opens a `stop` job.
    closed = await run_in_threadpool(_is_closed, db, run)
    target = await _settle_and_sample(db, run, force=force)
    await run_in_threadpool(_hold_stop, db, run_id)
    try:
        await _backend_delete(run_id, target)
    except UnavailableError:
        if force:
            logger.warning("Removing run %s with its job left behind", run_id)
        elif not closed:
            raise
    await run_in_threadpool(console.delete, run_id)
    await run_in_threadpool(_remove_row, db, run_id)
    return MessageResponse(message="Run removed")


async def delete_run(db: Session, access: Access, run: Run) -> MessageResponse:
    """Run `_delete_run` for an editor of the run's project.

    It is refused while the run's final usage cannot be recorded or, unless the run is
    closed, the backend cannot remove the job.
    """
    require(access, ProjectRole.EDITOR)
    return await _delete_run(db, run, force=False)


async def admin_delete_run(db: Session, admin: User, run: Run) -> MessageResponse:
    """Delete any run on an admin's behalf.

    This works even when its final usage cannot be recorded or its backend cannot
    remove the job. The route's access ladder audited it.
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
    "settle_and_sample",
    "settle_and_stop",
    "stop_job",
]
