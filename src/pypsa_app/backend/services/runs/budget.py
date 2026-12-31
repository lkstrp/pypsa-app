"""Cancelling a user's runs when their hard wallet is overdrawn."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import Run, RunStatus
from pypsa_app.backend.services.metering.wallets import overdraft
from pypsa_app.backend.services.runs.control import settle_and_stop
from pypsa_app.backend.services.runs.status import REASON_BUDGET, TERMINAL_STATUSES

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


@dataclass
class SoftWarning:
    """Held by one monitor so a soft overdraft is logged once, not every interval."""

    logged: bool = False


def cancel_for_budget(db: Session, user_id: uuid.UUID) -> bool:
    """Cancel every non-terminal run of the user with the budget reason, committed.

    Runs a worker holds only get the cancel flag, the rest settle here and hand their
    backend job to a ``stop`` job. Returns whether any run settled here.
    """
    run_ids = db.scalars(
        select(Run.id).where(
            Run.user_id == user_id, Run.status.not_in(TERMINAL_STATUSES)
        )
    ).all()
    settled = False
    for run_id in run_ids:
        target = queue.request_cancel(db, "run", run_id, reason=REASON_BUDGET)
        if target.held:
            continue
        if settle_and_stop(db, run_id, RunStatus.CANCELLED, reason=REASON_BUDGET):
            settled = True
    db.commit()
    return settled


def enforce_wallet(db: Session, user_id: uuid.UUID, warning: SoftWarning) -> None:
    """Cancel the user's runs on a hard overdraft, warn on a soft one."""
    state = overdraft(db, user_id)
    if state == "hard":
        cancel_for_budget(db, user_id)
    elif state == "soft" and not warning.logged:
        logger.warning("user %s is overdrawn on a soft wallet", user_id)
        warning.logged = True
