"""One lock per email address for the writes of its sign-ups and reset mails."""

import uuid

from sqlalchemy.orm import Session

from pypsa_app.backend.database import (
    SIGNUP_NAMESPACE,
    OwnerLock,
    advisory_xact_lock,
    begin_write,
)
from pypsa_app.backend.services.accounts.tokens import digest


def begin_address_write(db: Session, email: str) -> None:
    """Begin a write that no other write for this address overlaps, until it ends.

    Rolls ``db`` back first, so hash and check passwords before the call.
    """
    if db.in_transaction():
        db.rollback()
    begin_write(db)
    key = uuid.UUID(hex=digest(email.lower())[:32])
    advisory_xact_lock(db, OwnerLock(SIGNUP_NAMESPACE, key))
