"""Auth service: setup, register, login, sign-out, and password change."""

import logging
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import delete, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.auth.password import hash_password, verify_password
from pypsa_app.backend.auth.sign_ins import (
    end_sign_in,
    end_user_sign_ins,
    lock_user,
    open_sign_in,
)
from pypsa_app.backend.database import SweepLock, advisory_xact_lock, begin_write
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
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.services.accounts.email_outbox import (
    queue_admin_notice,
    queue_email,
    queue_verification,
)
from pypsa_app.backend.services.accounts.password_attempts import (
    PasswordAttempts,
    account,
    typed_name,
)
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
            "This password does not match the one chosen at sign-up. "
            "Check it, or register again."
        )


@dataclass(frozen=True)
class SignedIn:
    """A user and the secret of the sign-in just opened for them."""

    user: User
    secret: str


@dataclass(frozen=True)
class Registration:
    """A newly created user."""

    user: User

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


@dataclass(frozen=True)
class ResendOutcome:
    """The answer to a resend, the same whether or not a signup was waiting."""

    @property
    def response(self) -> MessageResponse:
        """The same body whether or not a signup was waiting."""
        return MessageResponse(
            message=(
                "If a sign-up is waiting for this address, a new link has been sent."
            )
        )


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
        password_hash=hash_password(body.password),
        role=UserRole.ADMIN,
        status=UserStatus.ACTIVE,
    )
    db.add(user)
    try:
        db.flush()
        secret = _sign_in_written_user(db, user)
        db.commit()
    except IntegrityError as e:
        db.rollback()
        raise ConflictError(_SETUP_DONE) from e
    db.refresh(user)
    logger.info("User signed in", extra={"user_id": str(user.id)})
    return SignedIn(user, secret)


def _delete_expired_signups(db: Session) -> None:
    db.execute(delete(PendingSignup).where(PendingSignup.expires_at <= utcnow()))


def _new_user_status() -> UserStatus:
    return (
        UserStatus.PENDING if settings.auth.registration_approval else UserStatus.ACTIVE
    )


def require_registration_enabled() -> None:
    """403 while self-service registration is off."""
    if not settings.auth.registration_enabled:
        msg = "Registration is disabled"
        raise ForbiddenError(msg)


def register(db: Session, body: RegisterRequest) -> RegisterOutcome:
    """Register an account, verified by email first when the instance requires it."""
    require_registration_enabled()

    if settings.auth.registration_verify_email:
        if registration_verification_problem(current()) is not None:
            msg = "Registration is unavailable: the instance cannot send email"
            raise UnavailableError(msg)
        return _register_unverified(db, body)
    return _register_direct(db, body)


def _register_unverified(db: Session, body: RegisterRequest) -> RegisterOutcome:
    """Park the signup until its emailed link is opened. No user row is written."""
    _delete_expired_signups(db)
    if db.scalar(select(User.id).where(username_matches(body.username))) is not None:
        db.commit()
        msg = "Username is already taken"
        raise ConflictError(msg)

    # Hashed on both branches below, so an existing address costs the same time.
    password_hash = hash_password(body.password)

    if db.scalar(select(User.id).where(email_matches(body.email))) is not None:
        queue_email(db, EmailTemplate.SIGNUP_ATTEMPT, recipient=body.email)
        db.commit()
        return RegisterOutcome(kind="verify_sent")

    pending = db.scalar(select(PendingSignup).where(PendingSignup.email == body.email))
    if pending is None:
        pending = PendingSignup(email=body.email)
        db.add(pending)
    pending.username = body.username
    pending.password_hash = password_hash
    # The email job mints the token, so a re-signup only kills the old link.
    pending.token_hash = None
    pending.expires_at = utcnow() + VERIFICATION_TTL
    try:
        db.flush()
        queue_verification(db, pending.id)
        db.commit()
    except IntegrityError:
        # A concurrent signup won the insert and queued the mail, so this is a success.
        db.rollback()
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
    db.add(user)
    try:
        # Nothing to approve once the account is already active.
        if status == UserStatus.PENDING:
            db.flush()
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


def confirm_signup(db: Session, token: str, password: str) -> Registration:
    """Turn a pending signup into a user.

    Raises 422 on a bad token or another password, 409 on a taken name.

    The password binds the link to the credentials: a later submission for the
    same address replaces them, and the mailbox owner must not activate those.
    """
    _delete_expired_signups(db)
    pending = db.scalar(
        select(PendingSignup).where(PendingSignup.token_hash == digest(token))
    )
    if pending is None:
        db.commit()
        raise VerificationTokenInvalidError
    if not verify_password(password, pending.password_hash):
        db.commit()
        raise SignupPasswordMismatchError

    taken = db.scalar(
        select(User.id).where(
            or_(username_matches(pending.username), email_matches(pending.email))
        )
    )
    if taken is not None:
        db.delete(pending)
        db.commit()
        raise SignupConflictError

    status = _new_user_status()
    user = User(
        username=pending.username,
        email=pending.email,
        password_hash=pending.password_hash,
        status=status,
    )
    db.add(user)
    db.delete(pending)
    try:
        if status == UserStatus.PENDING:
            db.flush()
            queue_admin_notice(db, user.id)
        db.commit()
    except IntegrityError as e:
        db.rollback()
        raise SignupConflictError from e
    db.refresh(user)

    return Registration(user=user)


def resend_verification(db: Session, email: str) -> ResendOutcome:
    """Send a fresh verification link for a live pending signup, none if absent."""
    _delete_expired_signups(db)
    pending = db.scalar(
        select(PendingSignup).where(PendingSignup.email == email.lower())
    )
    if pending is None:
        db.commit()
        return ResendOutcome()
    queue_verification(db, pending.id)
    db.commit()
    return ResendOutcome()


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

    Returns the new sign-in's secret. 403 on a wrong current password, 429 after
    too many of them.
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
    secret = _sign_in_written_user(db, locked)
    db.commit()
    logger.info("Password changed", extra=changed)
    return secret
