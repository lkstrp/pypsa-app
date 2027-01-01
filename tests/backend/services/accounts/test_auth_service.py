"""Unit tests for the auth service: setup, register, login, sign-out, password change.

Calls the service functions directly against the `db` world's migrated
session (no routers). The HTTP behavior these functions drive is covered
end-to-end by tests/backend/api/routes/test_auth_routes.py.
"""

import logging
import threading
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from sqlalchemy import delete, event, func, select, text, update
from sqlalchemy.orm import Session

from pypsa_app.backend.auth.password import hash_password, verify_password
from pypsa_app.backend.database import db_now, new_session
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
from pypsa_app.backend.services.accounts import email_outbox
from pypsa_app.backend.services.accounts import users as users_service
from pypsa_app.backend.services.accounts.password_attempts import PasswordAttempts
from pypsa_app.backend.services.accounts.tokens import digest
from pypsa_app.backend.services.projects import members as members_service
from tests.support.mail import FakeSmtp, outbox
from tests.support.races import meet_at_the_flush
from tests.support.settings import settings_override
from tests.support.sign_ins import is_signed_in, sign_in
from tests.support.users import (
    GOOD_PASSWORD,
    add_admin,
    add_alice,
    add_project,
    add_user,
    editor_access,
    lose_username_race,
    signup_credits,
)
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
    assert user.email_confirmed is True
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
    assert result.user.email_confirmed is False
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
    add_user(
        db,
        role=UserRole.ADMIN,
        status=UserStatus.DISABLED,
        email="off@example.com",
    )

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
    add_admin(db)

    auth_service.register(
        db,
        RegisterRequest(
            username="newbie", email="n@example.com", password=GOOD_PASSWORD
        ),
    )

    assert outbox(db) == ([], [])


# --- signup credit ------------------------------------------------------------

_CREDIT = {"enabled": True, "signup_credit": 10}


def test_setup_gives_the_first_admin_the_signup_credit(db: Session) -> None:
    settings_override(mode="server", billing=_CREDIT)

    user = auth_service.setup(
        db,
        SetupRequest(username="root", email="root@example.com", password=GOOD_PASSWORD),
    ).user

    assert signup_credits(db) == [(user.id, 10_000_000)]


@pytest.mark.parametrize("approval", [False, True], ids=["active", "pending"])
def test_a_direct_signup_gives_the_credit_once(db: Session, *, approval: bool) -> None:
    _direct(approval=approval, billing=_CREDIT)
    add_admin(db)

    user = _signup(db).user

    assert user.status == (UserStatus.PENDING if approval else UserStatus.ACTIVE)
    assert signup_credits(db) == [(user.id, 10_000_000)]


@pytest.mark.parametrize("approval", [False, True], ids=["active", "pending"])
def test_a_confirmed_signup_gives_the_credit_once(
    db: Session, smtp: FakeSmtp, *, approval: bool
) -> None:
    _verifying(approval=approval, billing=_CREDIT)
    add_admin(db)
    _signup(db)
    assert signup_credits(db) == []

    user = auth_service.confirm_signup(db, smtp.deliver_token(), GOOD_PASSWORD).user

    assert user.status == (UserStatus.PENDING if approval else UserStatus.ACTIVE)
    assert signup_credits(db) == [(user.id, 10_000_000)]


@pytest.mark.parametrize("raced", [False, True], ids=["taken", "taken-in-a-race"])
def test_a_signup_with_a_taken_name_leaves_no_credit(
    db: Session, *, raced: bool
) -> None:
    _direct(approval=False, billing=_CREDIT)
    add_admin(db)
    if raced:
        lose_username_race(db, "newbie")
    else:
        add_user(db, username="newbie")

    with pytest.raises(ConflictError) as exc_info:
        _signup(db)

    assert exc_info.value.detail == "Username or email is already taken"
    assert signup_credits(db) == []


def test_a_confirmed_signup_that_loses_its_name_in_a_race_leaves_no_credit(
    db: Session, smtp: FakeSmtp
) -> None:
    _verifying(approval=False, billing=_CREDIT)
    add_admin(db)
    _signup(db)
    token = smtp.deliver_token()
    lose_username_race(db, "newbie")

    with pytest.raises(auth_service.SignupConflictError):
        auth_service.confirm_signup(db, token, GOOD_PASSWORD)

    assert signup_credits(db) == []


# --- register with email verification ----------------------------------------


def _verifying(
    *, approval: bool = True, billing: dict[str, object] | None = None
) -> None:
    settings_override(
        mode="server",
        auth={
            "registration_enabled": True,
            "registration_verify_email": True,
            "registration_approval": approval,
            "smtp_host": "smtp.test",
        },
        app={"base_url": "http://app.test"},
        billing=billing or {},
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


def _direct(
    *, approval: bool, smtp: bool = True, billing: dict[str, object] | None = None
) -> None:
    settings_override(
        mode="server",
        auth={
            "registration_enabled": True,
            "registration_verify_email": False,
            "registration_approval": approval,
            "smtp_host": "smtp.test" if smtp else None,
        },
        billing=billing or {},
    )


def _pending_rows(db: Session) -> list[PendingSignup]:
    db.expire_all()
    return list(db.scalars(select(PendingSignup)))


def test_register_with_verification_writes_a_pending_row_and_no_user(
    db: Session,
) -> None:
    _verifying()
    add_admin(db)

    outcome = _signup(db)

    assert outcome.kind == "verify_sent"
    assert outcome.user is None
    assert db.scalar(select(User).where(User.username == "newbie")) is None
    (row,) = _pending_rows(db)
    assert (row.username, row.email) == ("newbie", "n@example.com")
    assert row.token_hash is None
    _assert_one_queued(db, EmailTemplate.VERIFICATION, row.id, "n@example.com")


def test_register_with_verification_but_no_smtp_is_refused(db: Session) -> None:
    _verifying()
    add_admin(db)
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


def test_a_later_signup_leaves_the_earlier_link_and_password_working(
    db: Session, smtp: FakeSmtp
) -> None:
    _verifying()
    add_admin(db)
    _signup(db, username="owner", password="the-owners-password")
    link = smtp.deliver_token()
    _no_raw_token_stored(db, link)
    _signup(db, username="intruder", password="the-intruders-password")
    smtp.drain()

    assert len(_pending_rows(db)) == 2
    registration = auth_service.confirm_signup(db, link, "the-owners-password")
    assert registration.user.username == "owner"


def test_expired_token_is_refused_and_the_row_cleaned_up(
    db: Session, smtp: FakeSmtp
) -> None:
    _verifying()
    add_admin(db)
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
    add_admin(db)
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
    assert registration.user.email_confirmed is True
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
    add_admin(db)
    _signup(db)
    token = smtp.deliver_token()
    add_user(db, username=username, email=email, password=GOOD_PASSWORD)

    with pytest.raises(auth_service.SignupConflictError) as exc_info:
        auth_service.confirm_signup(db, token, GOOD_PASSWORD)

    assert exc_info.value.status_code == 409
    assert exc_info.value.code == ErrorCode.SIGNUP_CONFLICT
    assert _pending_rows(db) == []


# --- several open sign-ups of one address ------------------------------------


def _open_signup(
    db: Session,
    username: str,
    password: str,
    token: str,
    *,
    age: int = 0,
    lives: int = 60,
) -> None:
    """One open sign-up of ``n@example.com``, ``age`` minutes old."""
    db.add(
        PendingSignup(
            username=username,
            email="n@example.com",
            password_hash=hash_password(password),
            token_hash=digest(token),
            created_at=utcnow() - timedelta(minutes=age),
            expires_at=utcnow() + timedelta(minutes=lives),
        )
    )
    db.commit()


def _two_open_signups(db: Session) -> None:
    _open_signup(db, "older", "password-of-the-older", "older-link", age=2)
    _open_signup(db, "newer", "password-of-the-newer", "newer-link", age=1)


@pytest.mark.parametrize("link", ["older", "newer"])
@pytest.mark.parametrize("own", ["older", "newer"])
def test_each_password_finishes_its_own_signup_through_either_link(
    db: Session, link: str, own: str
) -> None:
    _verifying(approval=False)
    add_admin(db)
    _two_open_signups(db)
    password = f"password-of-the-{own}"

    registration = auth_service.confirm_signup(db, f"{link}-link", password)

    assert registration.user.username == own
    assert verify_password(password, registration.user.password_hash or "")
    assert _pending_rows(db) == []
    for dead in ("older", "newer"):
        with pytest.raises(auth_service.VerificationTokenInvalidError):
            auth_service.confirm_signup(db, f"{dead}-link", f"password-of-the-{dead}")


@pytest.mark.parametrize(
    ("link", "completed"),
    [("older-link", "older"), ("other-link", "newer")],
    ids=["the-links-own-first", "then-the-newest"],
)
def test_the_same_password_takes_the_links_own_signup_and_then_the_newest(
    db: Session, link: str, completed: str
) -> None:
    _verifying()
    add_admin(db)
    _open_signup(db, "older", GOOD_PASSWORD, "older-link", age=3)
    _open_signup(db, "newer", GOOD_PASSWORD, "newer-link", age=1)
    _open_signup(db, "other", "another-password-entirely", "other-link", age=2)

    registration = auth_service.confirm_signup(db, link, GOOD_PASSWORD)

    assert registration.user.username == completed


def test_a_password_of_no_open_signup_makes_no_account_and_keeps_all(
    db: Session,
) -> None:
    _verifying()
    add_admin(db)
    _two_open_signups(db)

    with pytest.raises(auth_service.SignupPasswordMismatchError) as exc_info:
        auth_service.confirm_signup(db, "older-link", "no-signup-chose-this")

    assert str(exc_info.value.detail) == (
        "This password does not match your sign-up. Check it, or sign up again."
    )
    assert db.scalar(select(User).where(email_matches("n@example.com"))) is None
    assert sorted(r.username for r in _pending_rows(db)) == ["newer", "older"]


def test_an_expired_sibling_does_not_match(db: Session) -> None:
    _verifying()
    add_admin(db)
    _open_signup(db, "live", "password-of-the-live", "live-link")
    _open_signup(db, "gone", "password-of-the-gone", "gone-link", lives=-1)

    with pytest.raises(auth_service.SignupPasswordMismatchError):
        auth_service.confirm_signup(db, "live-link", "password-of-the-gone")


def test_a_taken_name_ends_only_the_signups_of_that_name(db: Session) -> None:
    _verifying()
    add_admin(db)
    _open_signup(db, "newbie", GOOD_PASSWORD, "first-link")
    _open_signup(db, "NewBie", GOOD_PASSWORD, "twin-link")
    _open_signup(db, "other", "password-of-the-other", "other-link")
    add_user(db, username="NEWBIE", email="else@example.com", password=GOOD_PASSWORD)

    with pytest.raises(auth_service.SignupConflictError):
        auth_service.confirm_signup(db, "first-link", GOOD_PASSWORD)

    assert [r.username for r in _pending_rows(db)] == ["other"]


def test_a_name_taken_in_parallel_ends_only_the_signups_of_that_name(
    db: Session,
) -> None:
    if db.get_bind().dialect.name != "postgresql":
        pytest.skip("SQLite's write lock lets no name be taken after the check")
    _verifying()
    add_admin(db)
    _open_signup(db, "newbie", GOOD_PASSWORD, "first-link")
    _open_signup(db, "other", "password-of-the-other", "other-link")
    taken: list[str] = []

    def _take_the_name(*_: object) -> None:
        if not taken:
            taken.append("newbie")
            with new_session() as other:
                add_user(other, username="newbie", email="else@example.com")

    event.listen(db, "before_flush", _take_the_name)

    with pytest.raises(auth_service.SignupConflictError):
        auth_service.confirm_signup(db, "first-link", GOOD_PASSWORD)

    assert taken
    assert [r.username for r in _pending_rows(db)] == ["other"]
    assert db.scalar(select(User).where(email_matches("n@example.com"))) is None


def _after_the_password_check(session: Session, act: Callable[[], object]) -> None:
    """Run ``act`` once at the first rollback of ``session``, after hashing."""
    ran: list[bool] = []

    def _once(_: Session) -> None:
        if not ran:
            ran.append(True)
            act()

    event.listen(session, "after_rollback", _once)


def test_two_parallel_confirmations_of_one_address_make_one_account(
    db: Session,
) -> None:
    _verifying(approval=False)
    add_admin(db)
    _two_open_signups(db)
    checked = threading.Barrier(2)
    flushing = threading.Barrier(2)
    overlapped: list[str] = []

    def _meet_after_the_check(name: str) -> None:
        # Both have read the rows and neither has written.
        checked.wait(timeout=30)
        overlapped.append(name)

    def _confirm(name: str) -> None:
        with new_session() as session:
            _after_the_password_check(session, lambda: _meet_after_the_check(name))
            # Without the address lock both get there before either commits.
            meet_at_the_flush(session, flushing)
            auth_service.confirm_signup(
                session, f"{name}-link", f"password-of-the-{name}"
            )

    with ThreadPoolExecutor(2) as pool:
        confirmations = [pool.submit(_confirm, n) for n in ("older", "newer")]
        errors = [c.exception(timeout=60) for c in confirmations]

    assert sorted(overlapped) == ["newer", "older"]
    assert errors.count(None) == 1
    (refusal,) = [e for e in errors if e is not None]
    # The loser waited and found its row gone, it never ran into a constraint.
    assert isinstance(refusal, auth_service.VerificationTokenInvalidError)
    accounts = db.scalars(select(User).where(email_matches("n@example.com"))).all()
    assert len(accounts) == 1
    assert _pending_rows(db) == []


def test_finishing_an_active_account_signs_it_in(db: Session) -> None:
    _verifying(approval=False)
    add_admin(db)
    _open_signup(db, "newbie", GOOD_PASSWORD, "the-link")

    registration = auth_service.confirm_signup(db, "the-link", GOOD_PASSWORD)

    assert registration.secret is not None
    assert is_signed_in(registration.secret)
    assert registration.user.last_login is not None


def test_finishing_a_waiting_account_signs_nobody_in(db: Session) -> None:
    _verifying(approval=True)
    add_admin(db)
    _open_signup(db, "newbie", GOOD_PASSWORD, "the-link")

    registration = auth_service.confirm_signup(db, "the-link", GOOD_PASSWORD)

    assert registration.secret is None
    assert _sign_in_count(db) == 0


def test_the_cleanup_of_expired_signups_skips_a_row_another_one_holds(
    db: Session,
) -> None:
    if db.get_bind().dialect.name != "postgresql":
        pytest.skip("SQLite has no row locks")
    _verifying()
    add_admin(db)
    _open_signup(db, "gone", GOOD_PASSWORD, "gone-link", lives=-1)

    def _confirm() -> None:
        with new_session() as session:
            auth_service.confirm_signup(session, "unknown-link", GOOD_PASSWORD)

    with new_session() as holder:
        holder.scalars(select(PendingSignup).with_for_update()).all()
        with ThreadPoolExecutor(1) as pool:
            confirmation = pool.submit(_confirm)
            try:
                error = confirmation.exception(timeout=10)
            finally:
                holder.rollback()

    assert isinstance(error, auth_service.VerificationTokenInvalidError)


# --- the mail limit of one address --------------------------------------------


def _notice(db: Session) -> None:
    add_user(db, username="holder", email="n@example.com", password=GOOD_PASSWORD)


@pytest.mark.parametrize(
    "links", [3, 0, 2], ids=["after-three-links", "after-three-notices", "after-a-mix"]
)
def test_the_fourth_mail_of_an_hour_is_neither_stored_nor_sent(
    db: Session, smtp: FakeSmtp, links: int
) -> None:
    _verifying()
    add_admin(db)
    for attempt in range(3):
        if attempt == links:
            _notice(db)
        _signup(db, username=f"newbie{attempt}")
    if links == 3:
        _notice(db)
    smtp.drain()
    rows = len(_pending_rows(db))

    outcome = _signup(db, username="fourth")

    assert outcome.kind == "verify_sent"
    assert len(_pending_rows(db)) == rows == links
    assert len(outbox(db)[0]) == 3
    smtp.drain()
    assert len(smtp.sent) == 3


def test_a_signup_above_the_limit_wakes_the_mails_waiting_out_a_backoff(
    db: Session, smtp: FakeSmtp
) -> None:
    _verifying()
    add_admin(db)
    for attempt in range(3):
        _signup(db, username=f"newbie{attempt}")
    _signup(db, username="other", email="other@example.com")
    db.execute(update(Job).values(run_after=db_now(timedelta(hours=5)), attempts=11))
    db.commit()
    assert smtp.drain() == 0

    _signup(db, username="fourth")

    assert sorted(db.scalars(select(Job.attempts))) == [0, 0, 0, 11]
    assert smtp.drain() == 3
    assert [m["To"] for m in smtp.sent] == ["n@example.com"] * 3
    assert len(outbox(db)[0]) == 4


def test_the_limit_counts_each_address_on_its_own(db: Session) -> None:
    _verifying()
    add_admin(db)
    for attempt in range(3):
        _signup(db, username=f"newbie{attempt}")

    _signup(db, username="other", email="other@example.com")

    assert len(outbox(db)[0]) == 4


_LATELY = timedelta(minutes=59)
_LONG_AGO = timedelta(minutes=61)


@pytest.mark.parametrize(
    ("created", "sent", "failed", "counts"),
    [
        (_LATELY, _LATELY, None, True),
        (_LONG_AGO, _LONG_AGO, None, False),
        (_LONG_AGO, _LATELY, None, True),
        (_LONG_AGO, None, None, True),
        (_LATELY, None, _LATELY, True),
        (_LONG_AGO, None, _LATELY, False),
    ],
    ids=[
        "written-lately",
        "older-than-an-hour",
        "sent-lately",
        "still-open",
        "failed-lately-written",
        "failed-long-ago-written",
    ],
)
def test_which_mails_count_towards_the_limit(
    db: Session,
    created: timedelta,
    sent: timedelta | None,
    failed: timedelta | None,
    *,
    counts: bool,
) -> None:
    now = utcnow()
    for _ in range(email_outbox.ADDRESS_MAIL_LIMIT):
        db.add(
            Email(
                template=EmailTemplate.VERIFICATION,
                recipient="n@example.com",
                created_at=now - created,
                sent_at=None if sent is None else now - sent,
                failed_at=None if failed is None else now - failed,
            )
        )
    db.commit()

    assert email_outbox.address_mail_allowed(db, "n@example.com") is not counts


def test_admin_notices_and_approval_mails_do_not_count(db: Session) -> None:
    for template in (EmailTemplate.NEW_USER_PENDING, EmailTemplate.ACCOUNT_APPROVED):
        for _ in range(email_outbox.ADDRESS_MAIL_LIMIT):
            db.add(Email(template=template, recipient="n@example.com"))
    db.commit()

    assert email_outbox.address_mail_allowed(db, "n@example.com")


def test_parallel_signups_of_one_address_end_with_three_rows(db: Session) -> None:
    _verifying()
    add_admin(db)
    requests = 5
    started = threading.Barrier(requests)
    flushing = threading.Barrier(requests)
    overlapped: list[int] = []

    def _meet_before_the_lock(number: int) -> None:
        # Every request is under way and none has written.
        started.wait(timeout=30)
        overlapped.append(number)

    def _register(number: int) -> str:
        with new_session() as session:
            _after_the_password_check(session, lambda: _meet_before_the_lock(number))
            # Without the address lock all count no mail and get there together.
            meet_at_the_flush(session, flushing)
            return _signup(session, username=f"newbie{number}").kind

    with ThreadPoolExecutor(requests) as pool:
        kinds = list(pool.map(_register, range(requests), timeout=60))

    assert sorted(overlapped) == list(range(requests))
    assert kinds == ["verify_sent"] * requests
    assert len(_pending_rows(db)) == 3
    assert len(outbox(db)[0]) == 3


# --- sign-up without confirmation ---------------------------------------------


def test_without_confirmation_a_search_by_the_address_finds_nobody(
    db: Session,
) -> None:
    _direct(approval=False)
    add_admin(db)
    outcome = _signup(db)
    assert outcome.kind == "active"
    owner = add_alice(db)
    project = add_project(db, owner)
    access = editor_access(project, role=ProjectRole.OWNER)

    by_address = members_service.lookup_users(db, access, "n@example.com")
    by_name = members_service.lookup_users(db, access, "newbie")

    assert by_address.data == []
    assert [u.username for u in by_name.data] == ["newbie"]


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
