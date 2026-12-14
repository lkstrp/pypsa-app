"""The `stop` job entry: own a run's backend job whose cancel was never confirmed.

The run settles terminal all the same, so no monitor watches the job any more. Each
attempt asks the backend to cancel again and meters the usage so far. An unconfirmed
cancel exits failed and the worker retries after its backoff, until the backend
confirms the stop or knows no such job, when a recorded final sample closes the job.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import ComputeBackendRow, Run
from pypsa_app.backend.services.runs.compute import resolve_backend_to_stop
from pypsa_app.worker.jobs.run import (
    RunNotFoundError,
    _best_effort_cancel,
    _record_usage,
    _spec_from,
    _stamp_stop,
)
from pypsa_app.worker.timing import REAL

if TYPE_CHECKING:
    import uuid

    from pypsa_app.backend.services.runs.compute import ComputeBackend
    from pypsa_app.worker.jobs.run import RunSpec

logger = logging.getLogger(__name__)


def _resolve_backend(backend_id: uuid.UUID) -> ComputeBackend:
    """The compute backend for the run's row, the retired local row included."""
    with new_session() as db:
        row = db.get(ComputeBackendRow, backend_id)
    if row is None:
        msg = f"backend {backend_id} no longer exists"
        raise RunNotFoundError(msg)
    return resolve_backend_to_stop(row)


async def _attempt(spec: RunSpec) -> bool:
    """Cancel the job and meter it, True once the stop is confirmed and its final
    sample recorded."""
    backend = _resolve_backend(spec.backend_id)
    try:
        stopped = await _best_effort_cancel(spec, backend)
        sampled = True
        with new_session() as db:
            run = db.get(Run, spec.run_id)
            if run is not None:
                # Only a confirmed stop closes the microVM's billing span.
                if stopped:
                    _stamp_stop(db, run, REAL)
                sampled = await _record_usage(
                    db, run, backend, spec, timing=REAL, final=stopped
                )
            # A failed final sample keeps the job, so a retry meters the tail.
            done = stopped and sampled
            if done:
                jobs.mark_done(db, "stop", spec.run_id)
            db.commit()
    finally:
        await backend.stop()
    return done


def _close(run_id: uuid.UUID) -> int:
    with new_session() as db:
        jobs.mark_done(db, "stop", run_id)
        db.commit()
    return jobs.Outcome.SETTLED


def _outcome(run_id: uuid.UUID) -> int:
    try:
        with new_session() as db:
            run = db.get(Run, run_id)
            if run is None:
                return _close(run_id)
            spec = _spec_from(run)
        stopped = asyncio.run(_attempt(spec))
    except RunNotFoundError:
        logger.warning(
            "The run's backend or project is gone, its job is left unstopped",
            extra={"run_id": str(run_id)},
        )
        return _close(run_id)
    return jobs.Outcome.SETTLED if stopped else jobs.Outcome.FAILED


def entry(run_id: uuid.UUID) -> int:
    """Retry the run's cancel and close the job once it is confirmed, returning
    settled or failed."""
    try:
        return _outcome(run_id)
    except Exception:
        logger.exception(
            "Stopping the run's job failed, the worker retries after its backoff",
            extra={"run_id": str(run_id)},
        )
        return jobs.Outcome.FAILED
