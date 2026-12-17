"""The `meter` job entry: own a settled run's final usage sample until it is taken.

The run settles terminal whether or not its final sample came back, so nothing else
meters it once the backend failed to report it. Each attempt asks the backend for the
final usage again. A failed one exits failed and the worker retries after its backoff,
until the backend reports the usage, when the sample is recorded and the job closes,
or past the attempts cap, when the job gives up and the sample stays missing.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from pypsa_app.backend.database import new_session
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.jobs.queue import METER_ATTEMPTS_CAP
from pypsa_app.backend.models import Run
from pypsa_app.worker.jobs._metering import _record_usage
from pypsa_app.worker.jobs._runspec import (
    RunNotFoundError,
    _resolve_backend,
    _spec_from,
)
from pypsa_app.worker.jobs.attempts import open_attempts
from pypsa_app.worker.timing import Timing

if TYPE_CHECKING:
    import uuid

    from pypsa_app.worker.jobs._runspec import RunSpec

logger = logging.getLogger(__name__)


async def _attempt(spec: RunSpec) -> bool:
    """Take the final sample, closing the job in the same commit, True once taken."""
    backend = _resolve_backend(spec.backend_id)
    try:
        with new_session() as db:
            run = db.get(Run, spec.run_id)
            taken = run is None or await _record_usage(
                db, run, backend, spec, timing=Timing(), final=True
            )
            if taken:
                queue.mark_done(db, "meter", spec.run_id)
            db.commit()
    finally:
        await backend.stop()
    return taken


def _close(run_id: uuid.UUID) -> int:
    with new_session() as db:
        queue.mark_done(db, "meter", run_id)
        db.commit()
    return queue.Outcome.SETTLED


def _outcome(run_id: uuid.UUID) -> int:
    try:
        with new_session() as db:
            run = db.get(Run, run_id)
            if run is None:
                return _close(run_id)
            spec = _spec_from(run)
        attempts = open_attempts("meter", run_id)
        if attempts > METER_ATTEMPTS_CAP:
            logger.warning(
                "Meter gave up after %d attempts, the final sample stays missing",
                attempts,
                extra={"run_id": str(run_id)},
            )
            return _close(run_id)
        taken = asyncio.run(_attempt(spec))
    except RunNotFoundError:
        logger.warning(
            "The run's backend or project is gone, its final sample stays missing",
            extra={"run_id": str(run_id)},
        )
        return _close(run_id)
    return queue.Outcome.SETTLED if taken else queue.Outcome.FAILED


def entry(run_id: uuid.UUID) -> int:
    """Retry the run's final usage sample and close the job once it is recorded,
    returning settled or failed.
    """
    try:
        return _outcome(run_id)
    except Exception:
        logger.exception(
            "Metering the run's final sample failed, the worker retries after its "
            "backoff",
            extra={"run_id": str(run_id)},
        )
        return queue.Outcome.FAILED
