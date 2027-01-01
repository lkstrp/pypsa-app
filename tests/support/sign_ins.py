"""Open a sign-in for a stored user, and ask whether a secret still signs in."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.auth.sign_ins import find_user, open_sign_in
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import User

if TYPE_CHECKING:
    import uuid


def sign_in(user_id: uuid.UUID) -> str:
    """The secret of a committed new sign-in of a user who has a password."""
    with new_session() as db:
        secret = open_sign_in(db, user_id, db.get_one(User, user_id).password_hash)
        assert secret is not None
        db.commit()
    return secret


def is_signed_in(secret: str) -> bool:
    """Whether a request whose cookie holds ``secret`` finds its user."""
    with new_session() as db:
        return find_user(db, secret) is not None
