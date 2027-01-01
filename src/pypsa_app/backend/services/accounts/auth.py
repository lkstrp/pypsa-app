"""Auth service: setup, register, login, sign-out, and password change."""

import logging
import uuid
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.auth.password import hash_password, verify_password
from pypsa_app.backend.auth.sign_ins import (
    end_sign_in,
    end_user_sign_ins,
    lock_user,
    open_sign_in,
)
from pypsa_app.backend.database import (
    SweepLock,
    advisory_xact_lock,
    begin_write,
    for_update_skip_locked,
)
from pypsa_app.backend.errors import (
    ConflictError,
    ErrorCode,
    ForbiddenError,
    UnauthenticatedError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.models import (
    EmailTemplate,
    PendingSignup,
    User,
    UserRole,
    UserStatus,
    email_matches,
    username_matches,
    utcnow,
)
from pypsa_app.backend.schemas.auth import (
    LoginRequest,
    RegisterRequest,
    RegisterResponse,
    SetupRequest,
    VerifyResponse,
)
from pypsa_app.backend.services.accounts.creation import add_account
from pypsa_app.backend.services.accounts.email_outbox import (
    SIGNUP_MAILS,
    address_mail_allowed,
    queue_admin_notice,
    queue_email,
    wake_address_mails,
)
from pypsa_app.backend.services.accounts.password_attempts import (
    PasswordAttempts,
    account,
    typed_name,
)
from pypsa_app.backend.services.accounts.reset_links import end_reset_links
from pypsa_app.backend.services.accounts.signup_lock import begin_address_write
from pypsa_app.backend.services.accounts.tokens import (
    VERIFICATION_TTL,
    digest,
)
from pypsa_app.backend.settings import (
    current,
    registration_verification_problem,
    settings,
)

logger = logging.getLogger(__name__)


class AccountPendingError(ForbiddenError):
    """The account exists but an admin has not approved it yet."""

    code = ErrorCode.ACCOUNT_PENDING

    def __init__(self) -> None:
        super().__init__("Your account is pending approval")


class AccountDisabledError(ForbiddenError):
    """The account was disabled by an admin."""

    code = ErrorCode.ACCOUNT_DISABLED

    def __init__(self) -> None:
        super().__init__("Your account is disabled")


class VerificationTokenInvalidError(UnprocessableError):
    """The verification token is unknown, already used or expired."""

    code = ErrorCode.VERIFICATION_TOKEN_INVALID

    def __init__(self) -> None:
        super().__init__("This verification link is invalid or has expired.")


class SignupConflictError(ConflictError):
    """The pending signup lost its username or email before it was confirmed."""

    code = ErrorCode.SIGNUP_CONFLICT

    def __init__(self) -> None:
        super().__init__(
            "This username or email was taken before your sign-up was confirmed."
        )


class SignupPasswordMismatchError(UnprocessableError):
    """The confirming password is not the one the pending signup chose."""

    code = ErrorCode.SIGNUP_PASSWORD_MISMATCH

    def __init__(self) -> None:
        super().__init__(
            "This password does not match your sign-up. Check it, or sign up again."
        )


@dataclass(frozen=True)
class SignedIn:
    """A user and the secret of the sign-in just opened for them."""

    user: User
    secret: str


@dataclass(frozen=True)
class Registration:
    """A newly created user, with a sign-in secret when the account is active."""

    user: User
    secret: str | None

    @property
    def response(self) -> VerifyResponse:
        """The wire body, whether the new user awaits approval."""
        pending = self.user.status == UserStatus.PENDING
        return VerifyResponse(status="pending" if pending else "active")


@dataclass(frozen=True)
class RegisterOutcome:
    """What register did."""

    kind: Literal["verify_sent", "pending", "active"]
    user: User | None = None

    @property
    def response(self) -> RegisterResponse:
        """The wire body."""
        outcome = "verify_email" if self.kind == "verify_sent" else self.kind
        return RegisterResponse(outcome=outcome)

    @property
    def status_code(self) -> int:
        """202 when a link was emailed, 201 when a user row exists."""
        return 202 if self.kind == "verify_sent" else 201


# Verified against when the identifier matches no user, so a missing account
# costs the same argon2 work as a wrong password and cannot be timed apart.
_DUMMY_HASH = hash_password("timing-equalizer")
_INVALID_CREDENTIALS = "Invalid credentials"
_WRONG_CURRENT = "Current password is incorrect"
_SETUP_DONE = "Setup has already been completed"


def login_capable_user_exists(db: Session) -> bool:
    """Whether a user with a password exists.

    Local mode's password-less system user must not count and suppress first-run setup.
    """
    return (
        db.scalar(select(User.id).where(User.password_hash.is_not(None)).limit(1))
        is not None
    )


def _sign_in_written_user(db: Session, user: User) -> str:
    """Open a sign-in for a user whose row this transaction has just flushed."""
    secret = open_sign_in(db, user.id, user.password_hash or "")
    if secret is None:
        msg = "the user written by this transaction was refused a sign-in"
        raise RuntimeError(msg)
    return secret


def setup(db: Session, body: SetupRequest) -> SignedIn:
    """Create the first admin and sign it in. 409 once a login-capable user exists.

    A closed setup is answered read-only, without the write lock. Otherwise setup
    ends any read transaction on ``db`` itself, which expires whatever the session
    had loaded.
    """
    if login_capable_user_exists(db):
        raise ConflictError(_SETUP_DONE)
    # The route's dependencies may have begun a read, and begin_write needs none.
    if db.in_transaction():
        db.rollback()
    # Serialize setups: a racing request waits here, then sees the first admin.
    # The unique constraints below stay as the backstop.
    begin_write(db)
    advisory_xact_lock(db, SweepLock.SETUP)
    if login_capable_user_exists(db):
        raise ConflictError(_SETUP_DONE)

    user = User(
        username=body.username,
        email=body.email,
        email_confirmed=True,
        password_hash=hash_password(body.password),
        role=UserRole.ADMIN,
        status=UserStatus.ACTIVE,
    )
    try:
        add_account(db, user)
        secret = _sign_in_written_user(db, user)
        db.commit()
    except IntegrityError as e:
        db.rollback()
        raise ConflictError(_SETUP_DONE) from e
    db.refresh(user)
    logger.info("User signed in", extra={"user_id": str(user.id)})
    return SignedIn(user, secret)


def _delete_expired_signups(db: Session) -> None:
    """Delete expired sign-ups, leaving rows another transaction holds."""
    expired = for_update_skip_locked(
        select(PendingSignup.id).where(PendingSignup.expires_at <= utcnow())
    )
    db.execute(
        delete(PendingSignup)
        .where(PendingSignup.id.in_(expired))
        .execution_options(synchronize_session=False)
    )


def _new_user_status() -> UserStatus:
    return (
        UserStatus.PENDING if settings.auth.registration_approval else UserStatus.ACTIVE
    )


def require_registration_enabled() -> None:
    """403 while self-service registration is off."""
    if not settings.auth.registration_enabled:
        msg = "Registration is disabled"
        raise ForbiddenError(msg)


def require_setup_done(db: Session) -> None:
    """409 while the setup is open, since a sign-up would close it without an admin."""
    if not login_capable_user_exists(db):
        msg = "This server is not set up yet"
        raise ConflictError(msg)


def register(db: Session, body: RegisterRequest) -> RegisterOutcome:
    """Register an account, verified by email first when the instance requires it.

    Raises 409 while the setup is open.
    """
    require_registration_enabled()
    require_setup_done(db)

    if settings.auth.registration_verify_email:
        if registration_verification_problem(current()) is not None:
            msg = "Registration is unavailable: the instance cannot send email"
            raise UnavailableError(msg)
        return _register_unverified(db, body)
    return _register_direct(db, body)


def _register_unverified(db: Session, body: RegisterRequest) -> RegisterOutcome:
    """Park the signup until its link is opened, silent above the mail limit."""
    if db.scalar(select(User.id).where(username_matches(body.username))) is not None:
        msg = "Username is already taken"
        raise ConflictError(msg)

    # Hashed whatever the address holds, so every case costs the same time.
    password_hash = hash_password(body.password)

    begin_address_write(db, body.email)
    _delete_expired_signups(db)
    allowed = address_mail_allowed(db, body.email, SIGNUP_MAILS)
    account_id = db.scalar(select(User.id).where(email_matches(body.email)))
    if not allowed:
        # The limit may be full of mails waiting out an SMTP outage.
        wake_address_mails(db, body.email, SIGNUP_MAILS)
    elif account_id is not None:
        queue_email(db, EmailTemplate.SIGNUP_ATTEMPT, recipient=body.email)
    else:
        pending = PendingSignup(
            username=body.username,
            email=body.email,
            password_hash=password_hash,
            # The email job mints the token.
            expires_at=utcnow() + VERIFICATION_TTL,
        )
        db.add(pending)
        db.flush()
        queue_email(
            db, EmailTemplate.VERIFICATION, ref_id=pending.id, recipient=body.email
        )
    db.commit()
    return RegisterOutcome(kind="verify_sent")


def _register_direct(db: Session, body: RegisterRequest) -> RegisterOutcome:
    """Create the user at once, pending admin approval unless the instance skips it."""
    conflict = db.scalar(
        select(User).where(
            or_(username_matches(body.username), email_matches(body.email))
        )
    )
    if conflict is not None:
        msg = "Username or email is already taken"
        raise ConflictError(msg)

    status = _new_user_status()
    user = User(
        username=body.username,
        email=body.email,
        password_hash=hash_password(body.password),
        status=status,
    )
    try:
        add_account(db, user)
        # Nothing to approve once the account is already active.
        if status == UserStatus.PENDING:
            queue_admin_notice(db, user.id)
        db.commit()
    except IntegrityError as e:
        db.rollback()
        msg = "Username or email is already taken"
        raise ConflictError(msg) from e
    db.refresh(user)

    if status == UserStatus.PENDING:
        return RegisterOutcome(kind="pending", user=user)
    return RegisterOutcome(kind="active", user=user)


@dataclass(frozen=True)
class _OpenSignup:
    """The values of a pending row, which outlive the transaction that read them."""

    id: uuid.UUID
    username: str
    email: str
    password_hash: str


def _open_signups_behind(db: Session, token: str) -> list[_OpenSignup]:
    """Every open sign-up of the link's address, its own first, then the newest."""
    live = PendingSignup.expires_at > utcnow()
    own = db.execute(
        select(PendingSignup.id, PendingSignup.email).where(
            PendingSignup.token_hash == digest(token), live
        )
    ).one_or_none()
    if own is None:
        return []
    rows = db.execute(
        select(
            PendingSignup.id,
            PendingSignup.username,
            PendingSignup.email,
            PendingSignup.password_hash,
        )
        .where(PendingSignup.email == own.email, live)
        .order_by(PendingSignup.created_at.desc())
    )
    return sorted((_OpenSignup(*row) for row in rows), key=lambda s: s.id != own.id)


def _delete_signups(db: Session, email: str, username: str | None = None) -> None:
    """Delete the address's sign-ups, only those of ``username`` when given."""
    stmt = delete(PendingSignup).where(PendingSignup.email == email)
    if username is not None:
        stmt = stmt.where(func.lower(PendingSignup.username) == func.lower(username))
    db.execute(stmt.execution_options(synchronize_session=False))


def confirm_signup(db: Session, token: str, password: str) -> Registration:
    """Turn a pending signup of the link's address into a user, signed in if active.

    Raises 422 on a bad token or a password of no open signup, 409 on a taken name
    or address. Also 409 while the setup is open, which leaves the signups in place.

    Any link of the address opens all its signups and the password picks one, so the
    mailbox owner cannot activate a stranger's.
    """
    require_setup_done(db)
    _delete_expired_signups(db)
    db.commit()
    signups = _open_signups_behind(db, token)
    if not signups:
        raise VerificationTokenInvalidError
    signup = next(
        (s for s in signups if verify_password(password, s.password_hash)), None
    )
    if signup is None:
        raise SignupPasswordMismatchError

    begin_address_write(db, signup.email)
    still_open = db.scalar(
        select(PendingSignup.id).where(
            PendingSignup.id == signup.id,
            PendingSignup.expires_at > utcnow(),
        )
    )
    if still_open is None:
        db.rollback()
        raise VerificationTokenInvalidError
    if db.scalar(select(User.id).where(email_matches(signup.email))) is not None:
        _delete_signups(db, signup.email)
        db.commit()
        raise SignupConflictError
    if db.scalar(select(User.id).where(username_matches(signup.username))) is not None:
        _delete_signups(db, signup.email, signup.username)
        db.commit()
        raise SignupConflictError

    user = User(
        username=signup.username,
        email=signup.email,
        email_confirmed=True,
        password_hash=signup.password_hash,
        status=_new_user_status(),
    )
    secret = None
    try:
        add_account(db, user)
        _delete_signups(db, signup.email)
        if user.status == UserStatus.ACTIVE:
            secret = _sign_in_written_user(db, user)
            user.update_last_login()
        else:
            queue_admin_notice(db, user.id)
        db.commit()
    except IntegrityError as e:
        db.rollback()
        begin_address_write(db, signup.email)
        _delete_signups(db, signup.email, signup.username)
        db.commit()
        raise SignupConflictError from e
    db.refresh(user)
    if secret is not None:
        logger.info("User signed in", extra={"user_id": str(user.id)})

    return Registration(user=user, secret=secret)


def login(db: Session, body: LoginRequest, attempts: PasswordAttempts) -> SignedIn:
    """Sign in by username or email.

    401 on bad creds, 403 for pending/disabled, 429 after too many wrong passwords.
    """
    subject = typed_name(body.identifier)
    user = db.scalar(
        select(User).where(
            or_(username_matches(body.identifier), email_matches(body.identifier))
        )
    )
    if user is None or user.password_hash is None:
        # Still verify against a dummy hash, so timing and count match a real miss.
        attempts.verify(subject, body.password, _DUMMY_HASH)
        raise UnauthenticatedError(_INVALID_CREDENTIALS)
    checked_hash = user.password_hash
    if not attempts.verify(subject, body.password, checked_hash):
        raise UnauthenticatedError(_INVALID_CREDENTIALS)

    # Credentials are correct past this point, so account status is disclosed
    # only to whoever actually holds its password.
    require_active(user)

    secret = open_sign_in(db, user.id, checked_hash)
    if secret is None:
        # A reset or a disabling overtook the check above.
        raise UnauthenticatedError(_INVALID_CREDENTIALS)
    user.update_last_login()
    db.commit()
    logger.info("User signed in", extra={"user_id": str(user.id)})
    return SignedIn(user, secret)


def require_active(user: User | None) -> User:
    """Return the user when active.

    401 with no identity, 403 when pending or disabled.
    """
    if user is None:
        msg = "Authentication required"
        raise UnauthenticatedError(msg)
    if user.status == UserStatus.PENDING:
        raise AccountPendingError
    if user.status == UserStatus.DISABLED:
        raise AccountDisabledError
    return user


def sign_out(db: Session, secret: str | None) -> None:
    """End the secret's sign-in. No-op when there is none."""
    if secret:
        end_sign_in(db, secret)
        db.commit()


def change_password(
    db: Session,
    user: User,
    current_password: str,
    new_password: str,
    *,
    attempts: PasswordAttempts,
) -> str:
    """Change the user's password, end all their sign-ins and open a new one.

    Open password reset links end as well. Returns the new sign-in's secret. 403 on a
    wrong current password, 429 after too many of them.
    """
    checked_hash = user.password_hash
    if checked_hash is None or not attempts.verify(
        account(user.id), current_password, checked_hash
    ):
        raise ForbiddenError(_WRONG_CURRENT)

    new_hash = hash_password(new_password)
    locked = lock_user(db, user.id)
    if (
        locked is None
        or locked.status != UserStatus.ACTIVE
        or locked.password_hash != checked_hash
    ):
        # A reset or a disabling overtook the check above.
        raise ForbiddenError(_WRONG_CURRENT)
    locked.password_hash = new_hash
    # Opening the sign-in re-reads the row, which would drop an unflushed hash.
    db.flush()
    # Built before the commit, which expires the row.
    changed = {"user_id": str(locked.id), "ended": end_user_sign_ins(db, locked.id)}
    end_reset_links(db, locked.id)
    secret = _sign_in_written_user(db, locked)
    db.commit()
    logger.info("Password changed", extra=changed)
    return secret
