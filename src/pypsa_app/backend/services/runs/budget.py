"""Cancelling a user's runs when their wallet is overdrawn."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import Run, RunStatus
from pypsa_app.backend.services.metering.wallets import overdrawn
from pypsa_app.backend.services.runs.control import settle_and_stop
from pypsa_app.backend.services.runs.status import REASON_BUDGET, TERMINAL_STATUSES

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session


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


def enforce_wallet(db: Session, user_id: uuid.UUID) -> None:
    """Cancel the user's runs once their wallet is overdrawn."""
    if overdrawn(db, user_id):
        cancel_for_budget(db, user_id)
