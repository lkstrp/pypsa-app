"""The stuck-run sweep, the net for runs no worker will settle.

``sweep_stuck_runs`` fails a run left QUEUED with an unclaimed or lapsed ``jobs`` row
while no worker serves runs, and a RUNNING run past ``runs.max_duration``. Both go
through ``transition`` so the first writer wins, and a timed-out run also gets a
``stop`` job for its backend job. One replica at a time runs it under
``SweepLock.RECONCILE``, from the tick (``worker/tick.py``).
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import TYPE_CHECKING

from sqlalchemy import exists, or_, select

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

from pypsa_app.backend.database import (
    SweepLock,
    db_now,
    new_session,
    try_advisory_xact_lock,
)
from pypsa_app.backend.jobs.liveness import live_worker_exists
from pypsa_app.backend.models import Job, Run, RunStatus, utcnow
from pypsa_app.backend.services.runs.control import settle_and_stop
from pypsa_app.backend.services.runs.status import (
    REASON_NO_WORKER,
    REASON_TIMED_OUT,
    transition,
)
from pypsa_app.backend.settings import settings


def _sweep_stuck(db: Session) -> int:
    """Fail queue-aged and over-long rows in one transaction, returning how many."""
    settled = 0
    if not live_worker_exists(db, "run"):
        queue_cutoff = utcnow() - timedelta(seconds=settings.runs.max_queue_age)
        unserved = exists().where(
            Job.kind == "run",
            Job.ref_id == Run.id,
            Job.done_at.is_(None),
            or_(Job.claimed_by.is_(None), Job.lease_until <= db_now()),
        )
        aged = db.scalars(
            select(Run.id).where(
                Run.status == RunStatus.QUEUED,
                Run.created_at < queue_cutoff,
                unserved,
            )
        ).all()
        for run_id in aged:
            # It never launched, so there is no backend job to stop.
            settled += transition(
                db,
                run_id,
                RunStatus.FAILED,
                reason=REASON_NO_WORKER,
                only_from=RunStatus.QUEUED,
            )
    duration_cutoff = utcnow() - timedelta(seconds=settings.runs.max_duration)
    over_long = db.scalars(
        select(Run.id).where(
            Run.status == RunStatus.RUNNING,
            Run.started_at < duration_cutoff,
        )
    ).all()
    for run_id in over_long:
        settled += settle_and_stop(
            db,
            run_id,
            RunStatus.FAILED,
            reason=REASON_TIMED_OUT,
            only_from=RunStatus.RUNNING,
        )
    return settled


def _sweep_locked() -> int:
    """Run the sweep while holding the advisory lock, 0 when another holds it."""
    with new_session() as db:
        if not try_advisory_xact_lock(db, SweepLock.RECONCILE):
            return 0
        settled = _sweep_stuck(db)
        db.commit()
        return settled


async def sweep_stuck_runs() -> int:
    """Fail QUEUED rows past the queue age cap and RUNNING rows past the duration cap.

    Queue age applies only while no instance serving runs is live, and to rows whose
    open job is unclaimed or holds a lapsed lease. A timed-out run's backend job goes to
    a ``stop`` job in the same commit. Returns how many runs it settled.
    """
    return await asyncio.to_thread(_sweep_locked)


__all__ = ["sweep_stuck_runs"]
