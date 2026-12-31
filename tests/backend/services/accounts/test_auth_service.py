"""Unit tests for the auth service: setup, register, login, sign-out, password change.

Calls the service functions directly against the `db` world's migrated
session (no routers). The HTTP behavior these functions drive is covered
end-to-end by tests/backend/api/routes/test_auth_routes.py.
"""

import logging
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from pypsa_app.backend.auth.password import verify_password
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import (
    ConflictError,
    ErrorCode,
    ForbiddenError,
    UnauthenticatedError,
    UnavailableError,
)
from pypsa_app.backend.models import (
    Email,
    EmailTemplate,
    Job,
    PendingSignup,
    Project,
    ProjectMember,
    ProjectRole,
    SignIn,
    User,
    UserRole,
    UserStatus,
    email_matches,
    utcnow,
)
from pypsa_app.backend.schemas.auth import LoginRequest, RegisterRequest, SetupRequest
from pypsa_app.backend.services.accounts import auth as auth_service
from pypsa_app.backend.services.accounts import users as users_service
from pypsa_app.backend.services.accounts.password_attempts import PasswordAttempts
from tests.support.mail import FakeSmtp, outbox
from tests.support.settings import settings_override
from tests.support.sign_ins import is_signed_in, sign_in
from tests.support.users import GOOD_PASSWORD, add_admin, add_alice, add_user
from tests.support.waiting import wait_for

_UNCOUNTED = PasswordAttempts(None)
_ALICE = LoginRequest(identifier="alice", password=GOOD_PASSWORD)
_RESET_PASSWORD = "set-by-the-admin"


class _Overtaken(PasswordAttempts):
    """Runs ``act`` between the password check and whatever follows it."""

    def __init__(self, act: Callable[[], None]) -> None:
        super().__init__(None)
        self._act = act

    def verify(self, subject: str, password: str, password_hash: str) -> bool:
        matches = super().verify(subject, password, password_hash)
        self._act()
        return matches


def _admin_resets(user: User) -> Callable[[], None]:
    """An admin's reset of ``user`` in a session of its own."""
    user_id = user.id

    def _act() -> None:
        with new_session() as other:
            users_service.reset_password(
                other,
                other.get_one(User, user_id),
                _RESET_PASSWORD,
                actor=other.scalar(select(User).where(User.username == "system")),
            )

    return _act


def _admin_disables(user: User) -> Callable[[], None]:
    """An admin's disabling of ``user`` in a session of its own."""
    user_id = user.id

    def _act() -> None:
        with new_session() as other:
            users_service.disable_user(
                other,
                other.get_one(User, user_id),
                actor=other.scalar(select(User).where(User.username == "system")),
            )

    return _act


def _sign_in_count(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(SignIn))


def _logged(caplog: pytest.LogCaptureFixture) -> logging.LogRecord:
    """The one record the auth service logged."""
    (record,) = [r for r in caplog.records if r.name == auth_service.__name__]
    return record


def _owned_project(db: Session, user: User) -> Project | None:
    """The project ``user`` holds an OWNER membership on, ownership having
    moved to ``project_members`` rather than a column on ``Project``."""
    return db.scalar(
        select(Project)
        .join(ProjectMember, ProjectMember.project_id == Project.id)
        .where(
            ProjectMember.user_id == user.id, ProjectMember.role == ProjectRole.OWNER
        )
    )


# --- setup --------------------------------------------------------------------


def test_setup_creates_an_admin_with_a_hash_and_no_project(db: Session) -> None:
    signed_in = auth_service.setup(
        db,
        SetupRequest(username="root", email="root@example.com", password=GOOD_PASSWORD),
    )

    user = signed_in.user
    assert is_signed_in(signed_in.secret)
    assert user.role == UserRole.ADMIN
    assert user.status == UserStatus.ACTIVE
    assert user.password_hash is not None
    assert verify_password(GOOD_PASSWORD, user.password_hash)
    assert _owned_project(db, user) is None


def test_second_setup_conflicts(db: Session) -> None:
    auth_service.setup(
        db,
        SetupRequest(username="root", email="root@example.com", password=GOOD_PASSWORD),
    )
    # setup takes the write lock up front, so it needs no transaction begun.
    db.commit()

    with pytest.raises(ConflictError) as exc_info:
        auth_service.setup(
            db,
            SetupRequest(
                username="root2", email="root2@example.com", password=GOOD_PASSWORD
            ),
        )

    assert exc_info.value.status_code == 409


# --- register -------------------------------------------------------------------


def test_register_disabled_raises_403(db: Session) -> None:
    settings_override(mode="server", auth={"registration_enabled": False})

    with pytest.raises(ForbiddenError) as exc_info:
        auth_service.register(
            db,
            RegisterRequest(
                username="newbie", email="n@example.com", password=GOOD_PASSWORD
            ),
        )

    assert exc_info.value.status_code == 403


def test_register_creates_an_active_user_when_approval_is_off(db: Session) -> None:
    _direct(approval=False)
    add_admin(db)

    result = auth_service.register(
        db,
        RegisterRequest(
            username="newbie", email="n@example.com", password=GOOD_PASSWORD
        ),
    )

    assert result.user.status == UserStatus.ACTIVE
    assert outbox(db) == ([], [])


def test_a_taken_name_or_email_is_409(db: Session) -> None:
    settings_override(
        mode="server",
        auth={"registration_enabled": True, "registration_verify_email": False},
    )
    add_user(db, username="taken", email="taken@example.com", password=GOOD_PASSWORD)
    answers = {}

    for name, email in (
        ("taken", "other@example.com"),
        ("fresh", "taken@example.com"),
        ("fresh", "Taken@Example.com"),
    ):
        body = RegisterRequest(username=name, email=email, password=GOOD_PASSWORD)
        try:
            auth_service.register(db, body)
        except ConflictError as exc:
            answers[name, email] = exc.status_code

    assert list(answers.values()) == [409] * 3, answers


def _assert_admin_notices(db: Session, user_id: uuid.UUID, *admins: str) -> None:
    """One open new_user_pending row per admin address, committed."""
    emails, jobs = outbox(db)
    assert sorted((e.template, e.ref_id, e.recipient) for e in emails) == [
        (EmailTemplate.NEW_USER_PENDING, user_id, a) for a in sorted(admins)
    ]
    assert sorted((j.ref_id, j.done_at) for j in jobs) == sorted(
        (e.id, None) for e in emails
    )


def test_a_direct_pending_signup_writes_one_notice_per_admin(db: Session) -> None:
    _direct(approval=True)
    add_admin(db, "a1")
    add_admin(db, "a2")

    result = auth_service.register(
        db,
        RegisterRequest(
            username="newbie", email="n@example.com", password=GOOD_PASSWORD
        ),
    )

    assert result.user.status == UserStatus.PENDING
    assert result.user.role == UserRole.MEMBER
    _assert_admin_notices(db, result.user.id, "a1@example.com", "a2@example.com")


def test_a_direct_pending_signup_writes_nothing_with_smtp_off(db: Session) -> None:
    _direct(approval=True, smtp=False)

    auth_service.register(
        db,
        RegisterRequest(
            username="newbie", email="n@example.com", password=GOOD_PASSWORD
        ),
    )

    assert outbox(db) == ([], [])


# --- register with email verification ----------------------------------------


def _verifying(*, approval: bool = True) -> None:
    settings_override(
        mode="server",
        auth={
            "registration_enabled": True,
            "registration_verify_email": True,
            "registration_approval": approval,
            "smtp_host": "smtp.test",
        },
        app={"base_url": "http://app.test"},
    )


def _signup(
    db: Session,
    username: str = "newbie",
    email: str = "n@example.com",
    password: str = GOOD_PASSWORD,
) -> auth_service.RegisterOutcome:
    return auth_service.register(
        db, RegisterRequest(username=username, email=email, password=password)
    )


def _assert_one_queued(
    db: Session,
    template: EmailTemplate,
    ref_id: uuid.UUID | None,
    recipient: str | None = None,
) -> None:
    """One emails row and one open ``email`` job for it, committed."""
    emails, jobs = outbox(db)
    assert [(e.template, e.ref_id, e.recipient) for e in emails] == [
        (template, ref_id, recipient)
    ]
    assert [(j.ref_id, j.done_at) for j in jobs] == [(emails[0].id, None)]


def _no_raw_token_stored(db: Session, token: str) -> None:
    """No column of any emails or jobs row equals or contains the token."""
    db.expire_all()
    for model in (Email, Job):
        for row in db.scalars(select(model)):
            for column in model.__table__.columns:
                assert token not in str(getattr(row, column.key))


def _direct(*, approval: bool, smtp: bool = True) -> None:
    settings_override(
        mode="server",
        auth={
            "registration_enabled": True,
            "registration_verify_email": False,
            "registration_approval": approval,
            "smtp_host": "smtp.test" if smtp else None,
        },
    )


def _pending_rows(db: Session) -> list[PendingSignup]:
    db.expire_all()
    return list(db.scalars(select(PendingSignup)))


def test_register_with_verification_writes_a_pending_row_and_no_user(
    db: Session,
) -> None:
    _verifying()

    outcome = _signup(db)

    assert outcome.kind == "verify_sent"
    assert outcome.user is None
    assert db.scalar(select(User).where(User.username == "newbie")) is None
    (row,) = _pending_rows(db)
    assert (row.username, row.email) == ("newbie", "n@example.com")
    assert row.token_hash is None
    _assert_one_queued(db, EmailTemplate.VERIFICATION, row.id)


def test_register_with_verification_but_no_smtp_is_refused(db: Session) -> None:
    _verifying()
    settings_override(auth={"smtp_host": None})

    with pytest.raises(UnavailableError):
        _signup(db)

    assert _pending_rows(db) == []


@pytest.mark.parametrize("taken", ["newbie", "NewBie"], ids=["same", "other-case"])
def test_register_with_verification_taken_username_is_409(
    db: Session, taken: str
) -> None:
    _verifying()
    add_user(db, username=taken, email="other@example.com", password=GOOD_PASSWORD)

    with pytest.raises(ConflictError) as exc_info:
        _signup(db)

    assert exc_info.value.status_code == 409
    assert "Username is already taken" in str(exc_info.value)
    assert _pending_rows(db) == []


@pytest.mark.parametrize(
    ("stored", "signup_email", "recipient"),
    [
        ("n@example.com", "n@example.com", "n@example.com"),
        ("bob@x.org", "Bob@X.org", "bob@x.org"),
        ("Alice@example.com", "Alice@example.com", "alice@example.com"),
    ],
    ids=["same", "signup-mixed-case", "stored-mixed-case"],
)
def test_register_with_verification_existing_email_gets_notice_and_no_row(
    db: Session, stored: str, signup_email: str, recipient: str
) -> None:
    _verifying()
    add_user(db, username="bob", email=stored, password=GOOD_PASSWORD)

    outcome = _signup(db, username="fresh", email=signup_email)

    assert outcome.kind == "verify_sent"
    assert outcome.user is None
    _assert_one_queued(db, EmailTemplate.SIGNUP_ATTEMPT, None, recipient=recipient)
    assert _pending_rows(db) == []


def test_reregistering_replaces_the_row_and_the_old_token_fails(
    db: Session, smtp: FakeSmtp
) -> None:
    _verifying()
    _signup(db, username="first")
    first = smtp.deliver_token()
    _signup(db, username="second")

    (row,) = _pending_rows(db)
    assert (row.username, row.token_hash) == ("second", None)
    with pytest.raises(auth_service.VerificationTokenInvalidError):
        auth_service.confirm_signup(db, first, GOOD_PASSWORD)
    registration = auth_service.confirm_signup(db, smtp.deliver_token(), GOOD_PASSWORD)
    assert registration.user.username == "second"


def test_confirm_needs_the_password_the_signup_chose(
    db: Session, smtp: FakeSmtp
) -> None:
    _verifying()
    _signup(db, username="owner", password="the-owners-password")
    # A second submission for the same address replaces the credentials.
    _signup(db, username="intruder", password="the-intruders-password")

    with pytest.raises(auth_service.SignupPasswordMismatchError):
        auth_service.confirm_signup(db, smtp.deliver_token(), "the-owners-password")

    assert db.scalar(select(User).where(email_matches("n@example.com"))) is None
    assert len(_pending_rows(db)) == 1


def test_expired_token_is_refused_and_the_row_cleaned_up(
    db: Session, smtp: FakeSmtp
) -> None:
    _verifying()
    _signup(db)
    token = smtp.deliver_token()
    (row,) = _pending_rows(db)
    row.expires_at = utcnow() - timedelta(seconds=1)
    db.commit()

    with pytest.raises(auth_service.VerificationTokenInvalidError) as exc_info:
        auth_service.confirm_signup(db, token, GOOD_PASSWORD)

    assert exc_info.value.status_code == 422
    assert exc_info.value.code == ErrorCode.VERIFICATION_TOKEN_INVALID
    assert _pending_rows(db) == []


def test_token_works_one_time(db: Session, smtp: FakeSmtp) -> None:
    _verifying()
    _signup(db)
    token = smtp.deliver_token()

    auth_service.confirm_signup(db, token, GOOD_PASSWORD)

    with pytest.raises(auth_service.VerificationTokenInvalidError):
        auth_service.confirm_signup(db, token, GOOD_PASSWORD)
    assert _pending_rows(db) == []


def test_confirm_creates_a_pending_user_and_queues_the_admin_notice(
    db: Session, smtp: FakeSmtp
) -> None:
    _verifying(approval=True)
    add_admin(db)
    _signup(db)
    token = smtp.deliver_token()
    db.execute(delete(Email))
    db.execute(delete(Job))
    db.commit()

    registration = auth_service.confirm_signup(db, token, GOOD_PASSWORD)

    assert registration.user.status == UserStatus.PENDING
    assert registration.user.email == "n@example.com"
    _assert_admin_notices(db, registration.user.id, "admin@example.com")
    assert _pending_rows(db) == []
    assert verify_password(GOOD_PASSWORD, registration.user.password_hash or "")


def test_confirm_creates_an_active_user_without_an_admin_notice_when_approval_is_off(
    db: Session, smtp: FakeSmtp
) -> None:
    _verifying(approval=False)
    add_admin(db)
    _signup(db)
    token = smtp.deliver_token()

    registration = auth_service.confirm_signup(db, token, GOOD_PASSWORD)

    assert registration.user.status == UserStatus.ACTIVE
    assert [e.template for e in outbox(db)[0]] == [EmailTemplate.VERIFICATION]


@pytest.mark.parametrize(
    ("username", "email"),
    [
        ("newbie", "else@example.com"),
        ("someone", "n@example.com"),
        ("someone", "N@example.com"),
    ],
    ids=["username", "email", "mixed-case-email"],
)
def test_confirm_loses_to_a_user_created_in_the_meantime(
    db: Session, smtp: FakeSmtp, username: str, email: str
) -> None:
    _verifying()
    _signup(db)
    token = smtp.deliver_token()
    add_user(db, username=username, email=email, password=GOOD_PASSWORD)

    with pytest.raises(auth_service.SignupConflictError) as exc_info:
        auth_service.confirm_signup(db, token, GOOD_PASSWORD)

    assert exc_info.value.status_code == 409
    assert exc_info.value.code == ErrorCode.SIGNUP_CONFLICT
    assert _pending_rows(db) == []


def test_resend_queues_one_more_verification_and_the_newest_link_wins(
    db: Session, smtp: FakeSmtp
) -> None:
    _verifying()
    _signup(db)
    old = smtp.deliver_token()
    (pending,) = _pending_rows(db)
    stored = (pending.token_hash, pending.expires_at)

    auth_service.resend_verification(db, "N@Example.com")

    (pending,) = _pending_rows(db)
    assert (pending.token_hash, pending.expires_at) == stored
    emails, jobs = outbox(db)
    assert [e.template for e in emails] == [EmailTemplate.VERIFICATION] * 2
    assert [j.done_at is None for j in jobs].count(True) == 1
    new = smtp.deliver_token()
    assert new != old
    _no_raw_token_stored(db, new)
    with pytest.raises(auth_service.VerificationTokenInvalidError):
        auth_service.confirm_signup(db, old, GOOD_PASSWORD)
    assert auth_service.confirm_signup(db, new, GOOD_PASSWORD).user.username == "newbie"


def _back_off(db: Session) -> None:
    """Put every open email job where a failed send leaves it: unleased, due later."""
    for job in outbox(db)[1]:
        job.run_after = utcnow() + timedelta(hours=5)
    db.commit()


def test_resend_while_the_first_mail_backs_off_wakes_it_instead_of_stacking(
    db: Session, smtp: FakeSmtp
) -> None:
    _verifying()
    _signup(db)
    _back_off(db)
    (first,), (job,) = outbox(db)

    auth_service.resend_verification(db, "n@example.com")

    emails, jobs = outbox(db)
    assert [e.id for e in emails] == [first.id]
    assert [j.id for j in jobs] == [job.id]
    token = smtp.deliver_token()
    assert len(smtp.sent) == 1
    assert smtp.drain() == 0
    assert auth_service.confirm_signup(db, token, GOOD_PASSWORD).user.username == (
        "newbie"
    )


def test_resignup_while_the_first_mail_backs_off_reuses_it(
    db: Session, smtp: FakeSmtp
) -> None:
    _verifying()
    _signup(db, username="first")
    _back_off(db)

    _signup(db, username="second")

    emails, jobs = outbox(db)
    assert len(emails) == 1
    assert len(jobs) == 1
    token = smtp.deliver_token()
    assert smtp.drain() == 0
    assert auth_service.confirm_signup(db, token, GOOD_PASSWORD).user.username == (
        "second"
    )


def test_resend_for_an_unknown_email_writes_nothing(db: Session) -> None:
    _verifying()

    auth_service.resend_verification(db, "nobody@example.com")

    assert outbox(db) == ([], [])


# --- login ------------------------------------------------------------------


def test_login_unknown_and_wrong_password_are_identical(db: Session) -> None:
    add_user(db, username="alice", email="alice@example.com", password=GOOD_PASSWORD)

    with pytest.raises(UnauthenticatedError) as wrong_exc:
        auth_service.login(
            db, LoginRequest(identifier="alice", password="nope"), _UNCOUNTED
        )
    with pytest.raises(UnauthenticatedError) as missing_exc:
        auth_service.login(
            db, LoginRequest(identifier="ghost", password=GOOD_PASSWORD), _UNCOUNTED
        )

    assert wrong_exc.value.status_code == missing_exc.value.status_code == 401
    assert wrong_exc.value.body() == missing_exc.value.body()


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (
            UserStatus.PENDING,
            {"detail": "Your account is pending approval", "code": "account_pending"},
        ),
        (
            UserStatus.DISABLED,
            {"detail": "Your account is disabled", "code": "account_disabled"},
        ),
    ],
)
def test_login_inactive_account_is_403_only_with_the_correct_password(
    db: Session, status: UserStatus, body: dict[str, str]
) -> None:
    add_user(
        db,
        username="waiter",
        status=status,
        email="w@example.com",
        password=GOOD_PASSWORD,
    )

    with pytest.raises(ForbiddenError) as exc_info:
        auth_service.login(
            db, LoginRequest(identifier="waiter", password=GOOD_PASSWORD), _UNCOUNTED
        )
    assert exc_info.value.status_code == 403
    assert exc_info.value.body() == body

    with pytest.raises(UnauthenticatedError) as wrong_exc:
        auth_service.login(
            db, LoginRequest(identifier="waiter", password="nope"), _UNCOUNTED
        )
    assert wrong_exc.value.status_code == 401


def test_login_opens_a_sign_in_and_stamps_the_last_login(db: Session) -> None:
    alice = add_alice(db)

    signed_in = auth_service.login(db, _ALICE, _UNCOUNTED)

    assert signed_in.user.id == alice.id
    assert is_signed_in(signed_in.secret)
    db.refresh(alice)
    assert alice.last_login is not None


@pytest.mark.parametrize("overtake", [_admin_resets, _admin_disables])
def test_a_login_overtaken_after_its_check_gets_no_sign_in(
    db: Session, overtake: Callable[[User], Callable[[], None]]
) -> None:
    alice = add_alice(db)

    with pytest.raises(UnauthenticatedError, match="Invalid credentials"):
        auth_service.login(db, _ALICE, _Overtaken(overtake(alice)))

    db.rollback()
    assert _sign_in_count(db) == 0


def test_a_login_waits_for_a_running_reset_and_gets_no_sign_in(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    if db.get_bind().dialect.name != "postgresql":
        pytest.skip("SQLite has no row locks")
    alice = add_alice(db)
    admin = db.scalar(select(User).where(User.username == "system"))
    commit = db.commit

    def _login() -> None:
        with new_session() as other:
            auth_service.login(other, _ALICE, _UNCOUNTED)

    def _blocked() -> bool | None:
        with new_session() as other:
            waiting = other.scalar(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND wait_event_type = 'Lock'"
                )
            )
        return waiting == 1 or None

    with ThreadPoolExecutor(1) as pool:
        logins = []

        def _commit_once_a_login_waits() -> None:
            logins.append(pool.submit(_login))
            wait_for(_blocked, timeout=30, interval=0.01, message="login never waited")
            assert not logins[0].done()
            commit()

        monkeypatch.setattr(db, "commit", _commit_once_a_login_waits)
        users_service.reset_password(db, alice, _RESET_PASSWORD, actor=admin)

        with pytest.raises(UnauthenticatedError, match="Invalid credentials"):
            logins[0].result(timeout=30)

    assert _sign_in_count(db) == 0


# --- change_password ---------------------------------------------------------


def test_change_password_wrong_current_raises_403_and_keeps_hash(
    db: Session,
) -> None:
    user = add_user(
        db, username="alice", email="alice@example.com", password=GOOD_PASSWORD
    )
    old_hash = user.password_hash

    with pytest.raises(ForbiddenError) as exc_info:
        auth_service.change_password(
            db,
            user,
            "wrong",
            "brand-new-secret",
            attempts=_UNCOUNTED,
        )

    assert exc_info.value.status_code == 403
    assert user.password_hash == old_hash


def test_change_password_ends_every_sign_in_and_opens_a_new_one(db: Session) -> None:
    alice = add_alice(db)
    old = [sign_in(alice.id), sign_in(alice.id)]

    secret = auth_service.change_password(
        db, alice, GOOD_PASSWORD, "brand-new-secret", attempts=_UNCOUNTED
    )

    assert not any(is_signed_in(s) for s in old)
    assert is_signed_in(secret)
    db.refresh(alice)
    assert verify_password("brand-new-secret", alice.password_hash)


def test_setup_and_login_log_who_signed_in(
    db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger=auth_service.__name__)
    root = SetupRequest(
        username="root", email="root@example.com", password=GOOD_PASSWORD
    )
    user_id = str(auth_service.setup(db, root).user.id)
    record = _logged(caplog)
    assert (record.message, record.user_id) == ("User signed in", user_id)

    caplog.clear()
    auth_service.login(
        db, LoginRequest(identifier="root", password=GOOD_PASSWORD), _UNCOUNTED
    )
    record = _logged(caplog)
    assert (record.message, record.user_id) == ("User signed in", user_id)


def test_change_password_logs_whose_sign_ins_ended(
    db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    alice = add_alice(db)
    user_id = str(alice.id)
    sign_in(alice.id)
    sign_in(alice.id)
    caplog.set_level(logging.INFO, logger=auth_service.__name__)

    auth_service.change_password(
        db, alice, GOOD_PASSWORD, "brand-new-secret", attempts=_UNCOUNTED
    )

    record = _logged(caplog)
    assert record.message == "Password changed"
    assert (record.user_id, record.ended) == (user_id, 2)


def test_change_password_changes_nothing_when_the_commit_fails(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice = add_alice(db)
    secret = sign_in(alice.id)

    def _fail() -> None:
        raise OSError("commit failed")

    with monkeypatch.context() as patched:
        patched.setattr(db, "commit", _fail)
        with pytest.raises(OSError, match="commit failed"):
            auth_service.change_password(
                db, alice, GOOD_PASSWORD, "brand-new-secret", attempts=_UNCOUNTED
            )
    db.rollback()

    assert verify_password(GOOD_PASSWORD, alice.password_hash)
    assert is_signed_in(secret)
    assert _sign_in_count(db) == 1


def test_a_password_change_overtaken_by_a_reset_keeps_the_reset_password(
    db: Session,
) -> None:
    alice = add_alice(db)

    with pytest.raises(ForbiddenError, match="Current password is incorrect"):
        auth_service.change_password(
            db,
            alice,
            GOOD_PASSWORD,
            "brand-new-secret",
            attempts=_Overtaken(_admin_resets(alice)),
        )

    db.rollback()
    assert verify_password(_RESET_PASSWORD, alice.password_hash)
    assert _sign_in_count(db) == 0


# --- sign_out -----------------------------------------------------------------


def test_sign_out_ends_the_given_sign_in_only(db: Session) -> None:
    alice = add_alice(db)
    mine, other = sign_in(alice.id), sign_in(alice.id)

    auth_service.sign_out(db, None)
    assert is_signed_in(mine)
    auth_service.sign_out(db, mine)

    assert not is_signed_in(mine)
    assert is_signed_in(other)
