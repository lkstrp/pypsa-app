"""Stopping a run: the stop gate, stamping a stop and best-effort cancel."""

from __future__ import annotations

import asyncio
import logging
from contextlib import contextmanager
from enum import Enum, auto
from typing import TYPE_CHECKING

from sqlalchemy import func, select, update

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import DomainError, NotFoundError
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import Run
from pypsa_app.backend.services.runs.status import TERMINAL_STATUSES
from pypsa_app.worker.jobs._runspec import RunNotFoundError

if TYPE_CHECKING:
    import uuid
    from collections.abc import Generator

    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.runs.compute import ComputeBackend
    from pypsa_app.worker.jobs._runspec import RunSpec
    from pypsa_app.worker.timing import Timing

logger = logging.getLogger(__name__)


class WorkerStopping(BaseException):
    """Raised by the child's SIGTERM handler.

    It leaves a live run and its job to the adopting worker, never inside
    ``stop_deferred``.
    """


class _StopGate:
    """Whether a stop may raise now."""

    deferred = False
    stopping = False
    settled = False


_gate = _StopGate()


@contextmanager
def stop_deferred() -> Generator[None]:
    """Hold off ``WorkerStopping`` across a write that must land.

    A stop arriving inside is dropped.
    """
    _gate.deferred = True
    try:
        yield
    finally:
        _gate.deferred = False


def deliver_stop() -> None:
    """Raise ``WorkerStopping`` on SIGTERM unless deferred."""
    if _gate.deferred:
        return
    raise WorkerStopping


def request_stop(task: asyncio.Task[object]) -> None:
    """Cancel ``task`` on SIGTERM unless deferred, settled or done.

    A signal that landed inside the deferred region is dispatched after ``deferred``
    cleared, ``settled`` covers it.
    """
    if _gate.deferred or _gate.settled or task.done():
        return
    _gate.stopping = True
    task.cancel()


def _convert_stop(exc: BaseException) -> BaseException:
    """Turn a `request_stop` cancellation into `WorkerStopping`, pass others through."""
    if not (isinstance(exc, asyncio.CancelledError) and _gate.stopping):
        return exc
    task = asyncio.current_task()
    assert task is not None  # noqa: S101 a stop is converted inside its task
    task.uncancel()
    _gate.stopping = False
    stopping = WorkerStopping()
    stopping.__cause__ = exc
    return stopping


class _StopRequest(Enum):
    """Why a run should stop."""

    SETTLED = auto()  # the row is terminal or gone
    CANCELLED = auto()  # the run's open job carries the cancel flag


def _read_stop_request(run_id: uuid.UUID) -> _StopRequest | None:
    """Return why the run should stop, None when it should not or the read failed.

    A settled row wins over the cancel flag.
    """
    try:
        with new_session() as db:
            status = db.scalar(select(Run.status).where(Run.id == run_id))
            job = queue.open_job(db, "run", run_id)
    except Exception:
        logger.warning("Could not read the state of run %s", run_id, exc_info=True)
        return None
    if status is None or status in TERMINAL_STATUSES:
        return _StopRequest.SETTLED
    if job is not None and job.cancel_requested:
        return _StopRequest.CANCELLED
    return None


def _stamp_stop(db: Session, run: Run, timing: Timing) -> None:
    """Record when the worker first saw a microVM run exited, first write wins."""
    db.execute(
        update(Run)
        .where(Run.id == run.id, Run.vm_cpus.is_not(None))
        .values(stopped_at=func.coalesce(Run.stopped_at, timing.now()))
    )
    db.refresh(run, ["stopped_at"])


def _commit_stop(spec: RunSpec, timing: Timing) -> None:
    """Stamp and commit the stop of a run in its own session."""
    with new_session() as db:
        run = db.get(Run, spec.run_id)
        if run is None:
            msg = f"run {spec.run_id} vanished mid-monitor"
            raise RunNotFoundError(msg)
        _stamp_stop(db, run, timing)
        db.commit()


async def _cancel_and_stamp(
    spec: RunSpec, backend: ComputeBackend, timing: Timing
) -> bool:
    """Ask the job to stop, fixing the billing cutoff once the stop is confirmed."""
    confirmed = await _best_effort_cancel(spec, backend)
    if confirmed:
        _commit_stop(spec, timing)
    return confirmed


async def _best_effort_cancel(spec: RunSpec, backend: ComputeBackend) -> bool:
    """Ask the backend to stop the job.

    False when the stop is unconfirmed, the failure logged.

    True when the cancel came back, which `ComputeBackend.cancel` does only once the
    job is terminal. A `NotFoundError` from it is confirmed too: `cancel` raises it
    only when the backend holds nothing under this id and workdir, never for a missing
    control file alone.
    """
    try:
        await backend.cancel(str(spec.run_id), str(spec.workdir))
    except NotFoundError:
        return True
    except DomainError:
        logger.warning(
            "Best-effort cancel failed for run %s", spec.run_id, exc_info=True
        )
        return False
    return True


def _hand_over_stop(db: Session, run_id: uuid.UUID) -> None:
    """Open a `stop` job that retries the cancel and meters the job until it ends.

    The run settles terminal and nothing else watches it then. The caller
    commits, in the transaction of the final sample, so no stop attempt samples
    against a total that sample has yet to raise.
    """
    queue.enqueue(db, "stop", run_id, group_key=f"run:{run_id}", wake=True)
    logger.warning("Run %s settles with its job unconfirmed stopped", run_id)
