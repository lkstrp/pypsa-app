"""The `stop` job entry: own a run's backend job whose cancel was never confirmed.

The run settles terminal all the same, so no monitor watches the job any more. Each
attempt asks the backend to cancel again and meters the usage so far, then enforces
the user's wallet as a monitor's metering tick does. An unconfirmed cancel exits
failed and the worker retries after its backoff, until the backend confirms the stop
or knows no such job, when a recorded final sample closes the job. A gone run, project
or backend, or an inactive backend, closes the job unstopped.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from pypsa_app.backend.database import new_session
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import (
    Run,
    RunTransfer,
)
from pypsa_app.backend.services.runs.budget import SoftWarning
from pypsa_app.backend.services.runs.usage import sample_run
from pypsa_app.worker.jobs._metering import _enforce_wallet
from pypsa_app.worker.jobs._runspec import (
    RunNotFoundError,
    _resolve_backend,
    _spec_from,
)
from pypsa_app.worker.jobs._stopping import _best_effort_cancel, _stamp_stop
from pypsa_app.worker.timing import REAL

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.worker.jobs._runspec import RunSpec

logger = logging.getLogger(__name__)


async def _attempt(spec: RunSpec) -> bool:
    """Cancel the job and meter it.

    Return True once the stop is confirmed and its final sample recorded.
    """
    backend = _resolve_backend(spec.backend_id, spec.project_id)
    try:
        stopped = await _best_effort_cancel(spec, backend)
        sampled = True
        with new_session() as db:
            run = db.get(Run, spec.run_id)
            user_id = None
            if run is not None:
                user_id = run.user_id
                # Only a confirmed stop closes the microVM's billing span.
                if stopped:
                    _stamp_stop(db, run, REAL)
                sampled = await sample_run(
                    db,
                    run,
                    backend,
                    str(spec.workdir),
                    now=REAL.now,
                    final=stopped,
                )
            # A failed final sample keeps the job, so a retry meters the tail.
            done = stopped and sampled
            db.commit()
            # A retry's sample can overdraw a hard wallet like a monitor's tick.
            # Ahead of closing the job, so a failed enforcement is retried.
            _enforce_wallet(db, spec.run_id, user_id, SoftWarning())
            if done:
                _mark_stopped(db, spec.run_id)
                db.commit()
    finally:
        await backend.stop()
    return done


def _mark_stopped(db: Session, run_id: uuid.UUID) -> None:
    """Close the `stop` job and wake the folder delivery that waits for it."""
    queue.mark_done(db, "stop", run_id)
    run = db.get(Run, run_id)
    if (
        run is not None
        and run.transfer is RunTransfer.RSYNC
        and queue.open_job(db, "delivery", run_id) is not None
    ):
        group = f"project:{run.project_id}"
        queue.enqueue(db, "delivery", run_id, group_key=group, wake=True)


def _close(run_id: uuid.UUID) -> int:
    with new_session() as db:
        _mark_stopped(db, run_id)
        db.commit()
    return queue.Outcome.SETTLED


def _outcome(run_id: uuid.UUID) -> int:
    try:
        with new_session() as db:
            run = db.get(Run, run_id)
            if run is None:
                return _close(run_id)
            if run.backend is not None and not run.backend.is_active:
                # An inactive backend refuses every retry, so the job would never close.
                logger.warning(
                    "The run's backend is inactive, its job is left unstopped",
                    extra={"run_id": str(run_id)},
                )
                return _close(run_id)
            spec = _spec_from(run)
        stopped = asyncio.run(_attempt(spec))
    except RunNotFoundError:
        logger.warning(
            "The run's backend or project is gone, its job is left unstopped",
            extra={"run_id": str(run_id)},
        )
        return _close(run_id)
    return queue.Outcome.SETTLED if stopped else queue.Outcome.FAILED


def entry(run_id: uuid.UUID) -> int:
    """Retry the run's cancel and close the job once it is confirmed.

    Return settled or failed.
    """
    try:
        return _outcome(run_id)
    except Exception:
        logger.exception(
            "Stopping the run's job failed, the worker retries after its backoff",
            extra={"run_id": str(run_id)},
        )
        return queue.Outcome.FAILED
