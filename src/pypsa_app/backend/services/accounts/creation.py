"""The one way to add an account, shared by every sign-up path."""

from sqlalchemy.orm import Session

from pypsa_app.backend.models import User
from pypsa_app.backend.services.metering.wallets import book_signup_credit


def add_account(db: Session, user: User) -> None:
    """Insert `user` with its signup credit. No commit.

    The flush raises `IntegrityError` when the username or email is taken.
    """
    db.add(user)
    # The ledger row has no ORM relationship that would order it after the user.
    db.flush()
    book_signup_credit(db, user.id)
