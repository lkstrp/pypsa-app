"""The `archive_log` job entry: archive a settled run's console log as one blob.

Held back by ``ARCHIVE_LOG_DELAY`` so the backend's console is complete. An
unavailable backend or a failed upload exits failed and the worker retries, bounded
for an unavailable backend by the archive window.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import TYPE_CHECKING

from pypsa_app.backend.database import new_session
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import Run
from pypsa_app.backend.models.runs import FINAL_LOG_STATES
from pypsa_app.backend.services.runs.console import archive
from pypsa_app.backend.settings import settings
from pypsa_app.worker.jobs._runspec import (
    RunNotFoundError,
    RunSpec,
    _resolve_backend,
    _spec_from,
    _tail_of,
)

if TYPE_CHECKING:
    import uuid


logger = logging.getLogger(__name__)


def _close(run_id: uuid.UUID) -> int:
    with new_session() as db:
        queue.mark_done(db, "archive_log", run_id)
        db.commit()
    return queue.Outcome.SETTLED


def _spec_of(run_id: uuid.UUID) -> RunSpec | None:
    """Return the run's spec, None when its backend or project is gone or inactive."""
    with new_session() as db:
        run = db.get(Run, run_id)
        if run is None or (run.backend is not None and not run.backend.is_active):
            return None
        try:
            return _spec_from(run)
        except RunNotFoundError:
            return None


async def _archive(run_id: uuid.UUID, spec: RunSpec | None) -> bool:
    window = timedelta(seconds=settings.runs.log_archive_window)
    if spec is None:
        return await archive(run_id, None, window=window)
    backend = _resolve_backend(spec.backend_id, spec.project_id)
    try:
        return await archive(run_id, _tail_of(backend, spec, "console"), window=window)
    finally:
        await backend.stop()


def _outcome(run_id: uuid.UUID) -> int:
    with new_session() as db:
        run = db.get(Run, run_id)
        final = run is None or run.log_state in FINAL_LOG_STATES
    if final:
        # Without a backend: `archive` only drops a local copy left behind.
        asyncio.run(_archive(run_id, None))
        return _close(run_id)
    try:
        spec = _spec_of(run_id)
        done = asyncio.run(_archive(run_id, spec))
    except RunNotFoundError:
        done = asyncio.run(_archive(run_id, None))
    return _close(run_id) if done else queue.Outcome.FAILED


def entry(run_id: uuid.UUID) -> int:
    """Archive the run's console log and close the job once it is final.

    Return settled, or failed so the worker retries after its backoff.
    """
    try:
        return _outcome(run_id)
    except Exception:
        logger.exception("Archiving the run's console log failed, the worker retries")
        return queue.Outcome.FAILED
