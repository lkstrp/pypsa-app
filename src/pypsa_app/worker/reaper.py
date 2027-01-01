"""The reaper: settle rows whose owner stopped renewing, prune finished jobs."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import delete

from pypsa_app.backend.auth.sign_ins import prune_sign_ins
from pypsa_app.backend.database import (
    SweepLock,
    db_now,
    new_session,
    try_advisory_xact_lock,
)
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.jobs.liveness import STALE_AFTER, current_instance_id
from pypsa_app.backend.jobs.outbox import prune_outbox
from pypsa_app.backend.models import Email, Instance
from pypsa_app.backend.services.accounts.reset_links import prune_reset_links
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
    sign_ins: int = 0
    reset_links: int = 0

    @property
    def total(self) -> int:
        return (
            self.turns
            + self.instances
            + self.pruned
            + self.emails
            + self.sign_ins
            + self.reset_links
        )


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
        sign_ins = prune_sign_ins(db)
        reset_links = prune_reset_links(db)
        db.commit()
    result = ReapResult(turns, instances, pruned, emails, sign_ins, reset_links)
    if result.total:
        logger.info(
            "Reaped %d turn(s) of stopped instances, "
            "%d instance row(s), "
            "%d old job/task row(s), "
            "%d old email row(s), "
            "%d ended sign-in(s), "
            "%d expired password reset link(s)",
            turns,
            instances,
            pruned,
            emails,
            sign_ins,
            reset_links,
        )
    return result


__all__ = ["ReapResult", "reap"]
