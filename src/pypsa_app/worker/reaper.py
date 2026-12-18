"""The reaper: settle rows whose owner stopped renewing, prune finished jobs."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import delete

from pypsa_app.backend.database import (
    SweepLock,
    db_now,
    new_session,
    try_advisory_xact_lock,
)
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.jobs.liveness import STALE_AFTER, current_instance_id
from pypsa_app.backend.jobs.outbox import prune_outbox
from pypsa_app.backend.models import CallbackOutbox, Email, Instance
from pypsa_app.backend.services.assistant.status import reap_stale_turns

if TYPE_CHECKING:
    from sqlalchemy.engine import CursorResult

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReapResult:
    """Rows settled in one pass, per kind."""

    turns: int = 0
    instances: int = 0
    pruned: int = 0
    emails: int = 0
    callbacks: int = 0

    @property
    def total(self) -> int:
        return self.turns + self.instances + self.pruned + self.emails + self.callbacks


def reap() -> ReapResult:
    """Run one reaper pass, or return zeros while another instance holds the lock."""
    with new_session() as db:
        if not try_advisory_xact_lock(db, SweepLock.REAPER):
            return ReapResult()
        turns = reap_stale_turns(db)
        # Owner columns carry no foreign key, so row order does not matter.
        deleted = db.execute(
            delete(Instance).where(
                Instance.heartbeat_at < db_now(-STALE_AFTER),
                Instance.id != current_instance_id(),
            )
        )
        instances = cast("CursorResult[Any]", deleted).rowcount
        pruned = queue.prune(db)
        emails = prune_outbox(db, Email, "email")
        callbacks = prune_outbox(db, CallbackOutbox, "callback")
        db.commit()
    result = ReapResult(turns, instances, pruned, emails, callbacks)
    if result.total:
        logger.info(
            "Reaped %d turn(s) of stopped instances, "
            "%d instance row(s), "
            "%d old job/task row(s), "
            "%d old email row(s), "
            "%d old callback row(s)",
            turns,
            instances,
            pruned,
            emails,
            callbacks,
        )
    return result


__all__ = ["ReapResult", "reap"]
