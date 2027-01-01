"""Set a new password through a mailed link."""

import logging
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.auth.password import hash_password
from pypsa_app.backend.auth.sign_ins import end_user_sign_ins, lock_user
from pypsa_app.backend.database import begin_write
from pypsa_app.backend.errors import ErrorCode, UnavailableError, UnprocessableError
from pypsa_app.backend.models import EmailTemplate, PasswordResetLink, utcnow
from pypsa_app.backend.services.accounts.email_outbox import (
    RESET_MAILS,
    address_mail_allowed,
    queue_email,
    wake_address_mails,
)
from pypsa_app.backend.services.accounts.reset_links import end_reset_links, may_reset
from pypsa_app.backend.services.accounts.signup_lock import begin_address_write
from pypsa_app.backend.services.accounts.tokens import digest
from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)


class ResetTokenInvalidError(UnprocessableError):
    """The link is unknown, used or expired, or its account may no longer reset."""

    code = ErrorCode.PASSWORD_RESET_TOKEN_INVALID

    def __init__(self) -> None:
        super().__init__("This link is not valid any more. Ask for a new one.")


def request_password_reset(db: Session, email: str) -> None:
    """Queue a reset mail for the typed address, silent above the mail limit.

    503 without a mail server. Never reads the accounts: the email job decides who
    gets a link, so neither the answer nor its duration tells whether one exists.
    """
    if not settings.smtp_enabled:
        msg = "This server cannot send email. Ask your administrator for a new password"
        raise UnavailableError(msg)
    begin_address_write(db, email)
    if address_mail_allowed(db, email, RESET_MAILS):
        queue_email(db, EmailTemplate.PASSWORD_RESET, recipient=email)
    else:
        # The limit may be full of mails waiting out an SMTP outage.
        wake_address_mails(db, email, RESET_MAILS)
    db.commit()


@dataclass(frozen=True)
class _OpenLink:
    """The values of a link row, which outlive the transaction that read them."""

    user_id: UUID
    email: str


def _open_link(db: Session, token: str) -> _OpenLink:
    """Return the unexpired link of the token, or refuse with 422."""
    row = db.execute(
        select(PasswordResetLink.user_id, PasswordResetLink.email).where(
            PasswordResetLink.token_hash == digest(token),
            PasswordResetLink.expires_at > utcnow(),
        )
    ).one_or_none()
    if row is None:
        raise ResetTokenInvalidError
    return _OpenLink(*row)


def redeem_password_reset(db: Session, token: str, password: str) -> None:
    """Set the password and end all sign-ins and links, in one transaction.

    422 on a link that is not open. Rolls ``db`` back first.
    """
    # Before the costly hash, so that random tokens stay cheap to refuse.
    user_id = _open_link(db, token).user_id
    password_hash = hash_password(password)

    db.rollback()
    begin_write(db)
    user = lock_user(db, user_id)
    # Read again under the lock, as a parallel use or disabling may have ended it.
    link = _open_link(db, token)
    if user is None or not may_reset(user) or user.email != link.email:
        raise ResetTokenInvalidError
    user.password_hash = password_hash
    ended = end_user_sign_ins(db, user_id)
    end_reset_links(db, user_id)
    db.commit()
    logger.info(
        "Password reset by mail", extra={"user_id": str(user_id), "ended": ended}
    )
