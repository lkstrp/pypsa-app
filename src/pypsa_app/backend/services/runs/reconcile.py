"""The stuck-run sweep, the net for runs no worker will settle.

``sweep_stuck_runs`` fails a run left QUEUED with an unclaimed or lapsed ``jobs`` row
while no worker serves runs, and a RUNNING run past ``runs.max_duration``, through
``transition`` so the first writer wins. One replica at a time runs it under
``SweepLock.RECONCILE``, from the tick (``worker/tick.py``).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING

from sqlalchemy import exists, or_, select

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

from pypsa_app.backend.database import (
    SweepLock,
    db_now,
    new_session,
    try_advisory_xact_lock,
)
from pypsa_app.backend.jobs.liveness import live_worker_exists
from pypsa_app.backend.models import Job, Run, RunStatus
from pypsa_app.backend.services.runs.control import stop_job
from pypsa_app.backend.services.runs.status import (
    REASON_NO_WORKER,
    REASON_TIMED_OUT,
    transition,
)
from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)


@dataclass
class _Swept:
    """What one sweep hands back for the post-commit steps."""

    settled: int = 0
    to_stop: list[uuid.UUID] = field(default_factory=list)


def _sweep_stuck(db: Session) -> _Swept:
    """Fail queue-aged and over-long rows through ``transition``, one transaction."""
    out = _Swept()

    candidates: list[tuple[uuid.UUID, RunStatus, str, bool]] = []
    if not live_worker_exists(db, "run"):
        queue_cutoff = db_now(-timedelta(seconds=settings.runs.max_queue_age))
        unserved = exists().where(
            Job.kind == "run",
            Job.ref_id == Run.id,
            Job.done_at.is_(None),
            or_(Job.claimed_by.is_(None), Job.lease_until <= db_now()),
        )
        candidates += [
            (run_id, RunStatus.QUEUED, REASON_NO_WORKER, False)
            for run_id in db.scalars(
                select(Run.id).where(
                    Run.status == RunStatus.QUEUED,
                    Run.created_at < queue_cutoff,
                    unserved,
                )
            )
        ]
    duration_cutoff = db_now(-timedelta(seconds=settings.runs.max_duration))
    candidates += [
        (run_id, RunStatus.RUNNING, REASON_TIMED_OUT, True)
        for run_id in db.scalars(
            select(Run.id).where(
                Run.status == RunStatus.RUNNING,
                Run.started_at < duration_cutoff,
            )
        )
    ]
    for run_id, only_from, reason, stop in candidates:
        won = transition(
            db, run_id, RunStatus.FAILED, reason=reason, only_from=only_from
        )
        if won is None:
            continue
        out.settled += 1
        if stop:
            out.to_stop.append(run_id)
    return out


def _sweep_locked() -> _Swept | None:
    """Run the sweep while holding the advisory lock, None when another holds it."""
    with new_session() as db:
        if not try_advisory_xact_lock(db, SweepLock.RECONCILE):
            return None
        result = _sweep_stuck(db)
        db.commit()
        return result


async def sweep_stuck_runs() -> int:
    """Fail QUEUED rows past the queue age cap and RUNNING rows past the duration cap.

    Queue age applies only while no instance serving runs is live, and to rows whose
    open job is unclaimed or holds a lapsed lease. A timed-out run's job is stopped
    after the commit, best-effort and isolated per run. Returns how many runs it
    settled, their callbacks are in the outbox.
    """
    swept = await asyncio.to_thread(_sweep_locked)
    if swept is None:
        return 0
    for run_id in swept.to_stop:
        try:
            await stop_job(run_id)
        except Exception:
            logger.warning(
                "Failed to stop job for forced-terminal run %s",
                run_id,
                exc_info=True,
            )
    return swept.settled


__all__ = ["sweep_stuck_runs"]
