"""Wallets with little credit, and what a scripted model call takes from them."""

import uuid

from sqlalchemy.orm import Session

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import LedgerEntry, LedgerKind
from pypsa_app.backend.services.metering.wallets import grant, update_wallet

CREDIT = 10_000
CALL_COST = 1_240_000
# The balance after one call, as the person reads it.
OVERDRAWN = "-1.23 EUR"


def add_credit(db: Session, user_id: uuid.UUID, *, hard_limit: bool = True) -> None:
    """Give the user a wallet holding one cent, committed."""
    update_wallet(db, user_id, {"hard_limit": hard_limit})
    grant(db, user_id, CREDIT, actor_id=user_id, note="x")


def pay_call(user_id: uuid.UUID) -> None:
    """Book one model call, as the meter does on its own session."""
    with new_session() as db:
        db.add(LedgerEntry(user_id=user_id, kind=LedgerKind.USAGE, amount=-CALL_COST))
        db.commit()
