"""Sign-ins, one row per signed-in browser.

A sign-in counts while it was used within ``auth.session_ttl`` and is younger than
``SIGN_IN_MAX_AGE``. The caller of a write commits, so ending sign-ins lands in the
same transaction as the change that causes it.
"""

import hashlib
import logging
import secrets
from datetime import timedelta
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

from sqlalchemy import delete, insert, or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from pypsa_app.backend.database import db_now, for_update_skip_locked, new_session
from pypsa_app.backend.models import SignIn, User, UserStatus
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from sqlalchemy.engine import CursorResult

logger = logging.getLogger(__name__)

SIGN_IN_MAX_AGE = timedelta(days=30)


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def _idle_limit() -> timedelta:
    return timedelta(seconds=settings.auth.session_ttl)


def lock_user(db: Session, user_id: UUID) -> User | None:
    """Lock the user's row until the transaction ends and re-read it.

    Unflushed changes to the loaded user are lost. Inserts that reference the user
    do not wait for the lock.
    """
    return db.scalar(
        select(User)
        .where(User.id == user_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )


def open_sign_in(db: Session, user_id: UUID, checked_hash: str) -> str | None:
    """Add a sign-in and return its secret, the only function that makes one.

    None when the user is gone or inactive, or when the stored password hash is no
    longer ``checked_hash``, the one the caller verified. The caller commits.
    """
    user = lock_user(db, user_id)
    if (
        user is None
        or user.status != UserStatus.ACTIVE
        or user.password_hash != checked_hash
    ):
        return None
    secret = secrets.token_urlsafe(32)
    db.execute(
        insert(SignIn).values(
            secret_hash=_digest(secret),
            user_id=user_id,
            created_at=db_now(),
            last_used_at=db_now(),
        )
    )
    return secret


def find_user(db: Session, secret: str, *, touch: bool = True) -> User | None:
    """Return the user the secret signs in, or None once the sign-in has ended.

    Past half of ``auth.session_ttl`` this also stamps the use, unless ``touch`` is off.
    """
    secret_hash = _digest(secret)
    row = db.execute(
        select(User, SignIn.last_used_at < db_now(-_idle_limit() / 2))
        .join(SignIn, SignIn.user_id == User.id)
        .where(
            SignIn.secret_hash == secret_hash,
            SignIn.last_used_at > db_now(-_idle_limit()),
            SignIn.created_at > db_now(-SIGN_IN_MAX_AGE),
        )
    ).one_or_none()
    if row is None:
        return None
    user, stamp_due = row
    if stamp_due and touch:
        _touch(secret_hash, user.id)
    return user


def _touch(secret_hash: str, user_id: UUID) -> None:
    """Stamp the use in a transaction of its own. A failure is only logged."""
    try:
        with new_session() as db:
            # The repeated condition lets parallel requests write once.
            db.execute(
                update(SignIn)
                .where(
                    SignIn.secret_hash == secret_hash,
                    SignIn.last_used_at < db_now(-_idle_limit() / 2),
                )
                .values(last_used_at=db_now())
                .execution_options(synchronize_session=False)
            )
            db.commit()
    except SQLAlchemyError:
        logger.warning(
            "Could not stamp the use of a sign-in",
            exc_info=True,
            extra={"user_id": str(user_id)},
        )


def end_sign_in(db: Session, secret: str) -> None:
    """Delete the secret's sign-in, if there is one. The caller commits."""
    db.execute(
        delete(SignIn)
        .where(SignIn.secret_hash == _digest(secret))
        .execution_options(synchronize_session=False)
    )


def end_user_sign_ins(db: Session, user_id: UUID) -> int:
    """Delete all of a user's sign-ins, returning the count. The caller commits."""
    result = db.execute(
        delete(SignIn)
        .where(SignIn.user_id == user_id)
        .execution_options(synchronize_session=False)
    )
    return int(cast("CursorResult[Any]", result).rowcount)


def prune_sign_ins(db: Session) -> int:
    """Delete the sign-ins past either limit, returning the count. The caller commits.

    Rows another transaction holds wait for the next pass, so this cannot deadlock
    with a reset that deletes the same user's rows.
    """
    ended = for_update_skip_locked(
        select(SignIn.secret_hash).where(
            or_(
                SignIn.last_used_at <= db_now(-_idle_limit()),
                SignIn.created_at <= db_now(-SIGN_IN_MAX_AGE),
            )
        )
    )
    result = db.execute(
        delete(SignIn)
        .where(SignIn.secret_hash.in_(ended))
        .execution_options(synchronize_session=False)
    )
    return int(cast("CursorResult[Any]", result).rowcount)
