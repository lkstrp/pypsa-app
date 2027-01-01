"""Links that set a new password: who may have one, making them and ending them."""

import secrets
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from pypsa_app.backend.auth.sign_ins import lock_user
from pypsa_app.backend.database import begin_write, for_update_skip_locked
from pypsa_app.backend.models import (
    PasswordResetLink,
    User,
    UserStatus,
    email_matches,
    utcnow,
)
from pypsa_app.backend.services.accounts.tokens import PASSWORD_RESET_TTL, digest

if TYPE_CHECKING:
    from sqlalchemy.engine import CursorResult


def may_reset(user: User) -> bool:
    """Whether the account may get a new password by mail.

    An unconfirmed address may belong to a stranger, after a typo at sign-up.
    """
    return (
        user.status == UserStatus.ACTIVE and user.email_confirmed and bool(user.email)
    )


def mint_reset_link(db: Session, address: str) -> tuple[str, str] | None:
    """Store a new link and return the account's address and the raw token.

    None when no account with this address may reset. Rolls ``db`` back first and
    commits the link, so it exists before its mail is sent. Older links stay valid.
    """
    if db.in_transaction():
        db.rollback()
    begin_write(db)
    user_id = db.scalar(select(User.id).where(email_matches(address)))
    # With the lock, a parallel disabling or reset either deletes this link or is
    # seen by the check.
    user = None if user_id is None else lock_user(db, user_id)
    if (
        user is None
        or not may_reset(user)
        or user.email is None
        or user.email.lower() != address.lower()
    ):
        db.rollback()
        return None
    email = user.email
    token = secrets.token_urlsafe(32)
    db.add(
        PasswordResetLink(
            token_hash=digest(token),
            user_id=user.id,
            email=email,
            expires_at=utcnow() + PASSWORD_RESET_TTL,
        )
    )
    db.commit()
    return email, token


def end_reset_links(db: Session, user_id: UUID) -> int:
    """Delete all of a user's links, returning the count. The caller commits."""
    result = db.execute(
        delete(PasswordResetLink)
        .where(PasswordResetLink.user_id == user_id)
        .execution_options(synchronize_session=False)
    )
    return int(cast("CursorResult[Any]", result).rowcount)


def prune_reset_links(db: Session) -> int:
    """Delete the expired links, returning the count. The caller commits.

    Rows another transaction holds wait for the next pass.
    """
    expired = for_update_skip_locked(
        select(PasswordResetLink.token_hash).where(
            PasswordResetLink.expires_at <= utcnow()
        )
    )
    result = db.execute(
        delete(PasswordResetLink)
        .where(PasswordResetLink.token_hash.in_(expired))
        .execution_options(synchronize_session=False)
    )
    return int(cast("CursorResult[Any]", result).rowcount)
