"""The stuck-run sweep, the net for runs no worker will settle.

``sweep_stuck_runs`` fails a RUNNING run past ``runs.max_duration``. It goes through
``transition`` so the first writer wins, and the run gets a ``stop`` job for its backend
job. One replica at a time runs it under ``SweepLock.RECONCILE``, from the tick
(``worker/tick.py``).
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import TYPE_CHECKING

from sqlalchemy import select

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

from pypsa_app.backend.database import (
    SweepLock,
    db_now,
    new_session,
    try_advisory_xact_lock,
)
from pypsa_app.backend.models import Run, RunStatus
from pypsa_app.backend.services.runs.control import settle_and_stop
from pypsa_app.backend.services.runs.status import REASON_TIMED_OUT
from pypsa_app.backend.settings import settings


def _sweep_stuck(db: Session) -> int:
    """Fail over-long RUNNING rows in one transaction, returning how many."""
    settled = 0
    duration_cutoff = db_now(-timedelta(seconds=settings.runs.max_duration))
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
    """Fail RUNNING rows past ``runs.max_duration``, returning how many it settled.

    A timed-out run's backend job goes to a ``stop`` job in the same commit.
    """
    return await asyncio.to_thread(_sweep_locked)


__all__ = ["sweep_stuck_runs"]
