"""Write an account email to the outbox with the change that triggers it."""

import logging
import secrets
import uuid
from datetime import timedelta

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from pypsa_app.backend.database import new_session
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.jobs.queue import EMAIL_ATTEMPTS_CAP
from pypsa_app.backend.models import (
    Email,
    EmailTemplate,
    PendingSignup,
    User,
    UserRole,
    UserStatus,
    utcnow,
)
from pypsa_app.backend.services.accounts.email import (
    RenderedEmail,
    render_account_approved,
    render_new_user_pending,
    render_password_reset,
    render_signup_attempt,
    render_verification,
    scrub_error,
    send,
)
from pypsa_app.backend.services.accounts.reset_links import mint_reset_link
from pypsa_app.backend.services.accounts.tokens import (
    VERIFICATION_TTL,
    digest,
    password_reset_link,
    verification_link,
)
from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)

# Mails of one group below that one address gets within the window.
ADDRESS_MAIL_LIMIT = 3
ADDRESS_MAIL_WINDOW = timedelta(hours=1)
# Each group is counted on its own, so sign-up tries by a stranger block no reset.
SIGNUP_MAILS = (EmailTemplate.VERIFICATION, EmailTemplate.SIGNUP_ATTEMPT)
RESET_MAILS = (EmailTemplate.PASSWORD_RESET,)


def queue_email(
    db: Session,
    template: EmailTemplate,
    *,
    ref_id: uuid.UUID | None = None,
    recipient: str | None = None,
) -> Email | None:
    """Add an outbox row and its open ``email`` job, or nothing while SMTP is off.

    The caller commits, so both land with the account change.
    """
    if not settings.smtp_enabled:
        return None
    row = Email(template=template, ref_id=ref_id, recipient=recipient)
    db.add(row)
    db.flush()
    queue.enqueue(db, "email", row.id, group_key=None)
    return row


def address_mail_allowed(
    db: Session, address: str, group: tuple[EmailTemplate, ...]
) -> bool:
    """Whether another mail of ``group`` may go to ``address``, locked by the caller."""
    since = utcnow() - ADDRESS_MAIL_WINDOW
    counted = db.scalar(
        select(func.count())
        .select_from(Email)
        .where(
            Email.recipient == address,
            Email.template.in_(group),
            # Unsent mails count at any age, or they pile up during an SMTP outage.
            or_(
                Email.created_at > since,
                Email.sent_at > since,
                and_(Email.sent_at.is_(None), Email.failed_at.is_(None)),
            ),
        )
    )
    return (counted or 0) < ADDRESS_MAIL_LIMIT


def wake_address_mails(
    db: Session, address: str, group: tuple[EmailTemplate, ...]
) -> None:
    """Retry the unsent mails of ``group`` to ``address`` now. The caller commits."""
    unsent = select(Email.id).where(
        Email.recipient == address,
        Email.template.in_(group),
        Email.sent_at.is_(None),
        Email.failed_at.is_(None),
    )
    queue.wake_waiting(db, "email", unsent)


def admin_addresses(db: Session) -> list[str]:
    """Return the email address of every active admin that has one."""
    return [
        e
        for e in db.scalars(
            select(User.email).where(
                User.role == UserRole.ADMIN,
                User.status == UserStatus.ACTIVE,
                User.email.is_not(None),
            )
        )
        if e is not None
    ]


def queue_admin_notice(db: Session, user_id: uuid.UUID) -> list[Email]:
    """Queue the pending-user notice once per admin address.

    One row per admin, so a refused address retries alone and the others get one copy.
    """
    if not settings.smtp_enabled:
        return []
    rows = (
        queue_email(db, EmailTemplate.NEW_USER_PENDING, ref_id=user_id, recipient=to)
        for to in admin_addresses(db)
    )
    return [row for row in rows if row is not None]


def _fail(db: Session, row: Email, reason: str) -> None:
    """Mark the row failed with ``reason`` and close its job. Commits."""
    row.failed_at = utcnow()
    row.last_error = reason
    queue.mark_done(db, "email", row.id)
    db.commit()


_Prepared = tuple[list[str], RenderedEmail] | str


def _verification(db: Session, ref_id: uuid.UUID | None) -> _Prepared:
    pending = db.get(PendingSignup, ref_id) if ref_id else None
    if pending is None or pending.expires_at <= utcnow():
        return "signup no longer pending"
    # A fresh token per attempt: the previous link stops working.
    token = secrets.token_urlsafe(32)
    pending.token_hash = digest(token)
    pending.expires_at = utcnow() + VERIFICATION_TTL
    db.commit()
    mail = render_verification(verification_link(token))
    return [pending.email], mail


def _password_reset(db: Session, address: str | None) -> _Prepared:
    """Make a link per attempt, so a retry never breaks one that did arrive."""
    if address is None:
        return "no recipient"
    minted = mint_reset_link(db, address)
    if minted is None:
        return "no account to reset"
    email, token = minted
    return [email], render_password_reset(password_reset_link(token))


def _about_user(db: Session, row: Email) -> _Prepared:
    user = db.get(User, row.ref_id) if row.ref_id else None
    if user is None:
        return "user deleted"
    if row.template is EmailTemplate.ACCOUNT_APPROVED:
        if not user.email:
            return "user has no email"
        return [user.email], render_account_approved()
    return _admin_notice(db, user, row.recipient)


def _admin_notice(db: Session, user: User, to: str | None) -> _Prepared:
    if user.status != UserStatus.PENDING:
        return "user no longer pending"
    if to is None:
        return "no recipient"
    if to not in admin_addresses(db):
        return "recipient no longer an active admin"
    return [to], render_new_user_pending(user.username)


def _recipients_and_mail(db: Session, row: Email) -> _Prepared:
    """Return what to send and to whom, or the reason there is nothing to send."""
    if row.template is EmailTemplate.SIGNUP_ATTEMPT:
        if row.recipient is None:
            return "no recipient"
        return [row.recipient], render_signup_attempt(row.recipient)
    if row.template is EmailTemplate.VERIFICATION:
        return _verification(db, row.ref_id)
    if row.template is EmailTemplate.PASSWORD_RESET:
        return _password_reset(db, row.recipient)
    return _about_user(db, row)


def _attempt(db: Session, row: Email) -> None:
    """Send the row once, or fail it for good. Raises on a send failure."""
    prepared = _recipients_and_mail(db, row)
    if isinstance(prepared, str):
        _fail(db, row, prepared)
        return
    recipients, mail = prepared
    for to in recipients:
        send(to, mail)
    row.attempts += 1
    row.sent_at = utcnow()
    queue.mark_done(db, "email", row.id)
    db.commit()


def deliver_email(email_id: uuid.UUID) -> bool:
    """Render and send one outbox email. True when the job should retry.

    Delivery is at-least-once: a crash after the SMTP send and before ``sent_at``
    sends again, and for verification and password reset with a new link.
    """
    with new_session() as db:
        row = db.get(Email, email_id)
        job = queue.open_job(db, "email", email_id)
        if row is None or job is None:
            return False
        claimed = job.attempts
        if claimed > EMAIL_ATTEMPTS_CAP:
            _fail(db, row, f"gave up after {claimed} attempts")
            return False
        if not settings.smtp_enabled:
            _fail(db, row, "SMTP not configured")
            return False
        try:
            _attempt(db, row)
        except Exception as exc:  # noqa: BLE001 every failure is a failed attempt
            db.rollback()
            return _record_failure(db, email_id, exc, claimed)
        return False


def _record_failure(
    db: Session, email_id: uuid.UUID, exc: Exception, claimed: int
) -> bool:
    """Count a failed attempt. True while the queue should retry it."""
    row = db.get_one(Email, email_id)
    row.attempts += 1
    row.last_error = scrub_error(exc)
    if claimed < EMAIL_ATTEMPTS_CAP:
        db.commit()
        return True
    row.failed_at = utcnow()
    queue.mark_done(db, "email", email_id)
    db.commit()
    logger.warning(
        "Email %s (%s) failed for good after %d attempts: %s",
        email_id,
        row.template.value,
        claimed,
        row.last_error,
    )
    return False
