"""Unit tests for the auth service: setup, register, login, sign-out, password change.

Calls the service functions directly against the `db` world's migrated
session (no routers). The HTTP behavior these functions drive is covered
end-to-end by tests/backend/api/routes/test_auth_routes.py.
"""

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from pypsa_app.backend.auth.password import verify_password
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
    User,
    UserRole,
    UserStatus,
    email_matches,
    utcnow,
)
from pypsa_app.backend.schemas.auth import LoginRequest, RegisterRequest, SetupRequest
from pypsa_app.backend.services.accounts import auth as auth_service
from tests.support.mail import FakeSmtp, outbox
from tests.support.settings import settings_override
from tests.support.users import GOOD_PASSWORD, add_user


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


def test_setup_creates_an_admin_with_a_hash(db: Session) -> None:
    user = auth_service.setup(
        db,
        SetupRequest(username="root", email="root@example.com", password=GOOD_PASSWORD),
    )

    assert user.role == UserRole.ADMIN
    assert user.status == UserStatus.ACTIVE
    assert user.password_hash is not None
    assert verify_password(GOOD_PASSWORD, user.password_hash)


def test_setup_leaves_zero_projects(db: Session) -> None:
    user = auth_service.setup(
        db,
        SetupRequest(username="root", email="root@example.com", password=GOOD_PASSWORD),
    )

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


def test_setup_succeeds_when_only_the_system_user_exists(db: Session) -> None:
    """The password-less system row the `db` world seeds must not count."""
    assert auth_service.login_capable_user_exists(db) is False
    db.rollback()

    user = auth_service.setup(
        db,
        SetupRequest(username="root", email="root@example.com", password=GOOD_PASSWORD),
    )

    assert user.role == UserRole.ADMIN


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


def test_register_enabled_creates_a_pending_user_when_approval_is_on(
    db: Session,
) -> None:
    settings_override(
        mode="server",
        auth={
            "registration_enabled": True,
            "registration_verify_email": False,
            "registration_approval": True,
        },
    )

    result = auth_service.register(
        db,
        RegisterRequest(
            username="newbie", email="n@example.com", password=GOOD_PASSWORD
        ),
    )

    assert result.user.status == UserStatus.PENDING
    assert result.user.role == UserRole.MEMBER
    # A pending account gets zero projects too.
    assert _owned_project(db, result.user) is None


def test_register_creates_an_active_user_when_approval_is_off(db: Session) -> None:
    _direct(approval=False)
    add_user(
        db,
        username="admin",
        role=UserRole.ADMIN,
        email="admin@example.com",
        password=GOOD_PASSWORD,
    )

    result = auth_service.register(
        db,
        RegisterRequest(
            username="newbie", email="n@example.com", password=GOOD_PASSWORD
        ),
    )

    assert result.user.status == UserStatus.ACTIVE
    assert outbox(db) == ([], [])


def test_register_duplicate_username_is_409(db: Session) -> None:
    settings_override(
        mode="server",
        auth={"registration_enabled": True, "registration_verify_email": False},
    )
    add_user(db, username="taken", email="taken@example.com", password=GOOD_PASSWORD)

    with pytest.raises(ConflictError) as exc_info:
        auth_service.register(
            db,
            RegisterRequest(
                username="taken", email="other@example.com", password=GOOD_PASSWORD
            ),
        )

    assert exc_info.value.status_code == 409


def test_register_duplicate_email_is_409(db: Session) -> None:
    settings_override(
        mode="server",
        auth={"registration_enabled": True, "registration_verify_email": False},
    )
    add_user(db, username="taken", email="dup@example.com", password=GOOD_PASSWORD)

    with pytest.raises(ConflictError) as exc_info:
        auth_service.register(
            db,
            RegisterRequest(
                username="fresh", email="dup@example.com", password=GOOD_PASSWORD
            ),
        )

    assert exc_info.value.status_code == 409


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
    add_user(
        db,
        username="a1",
        role=UserRole.ADMIN,
        email="a1@example.com",
        password=GOOD_PASSWORD,
    )
    add_user(
        db,
        username="a2",
        role=UserRole.ADMIN,
        email="a2@example.com",
        password=GOOD_PASSWORD,
    )

    result = auth_service.register(
        db,
        RegisterRequest(
            username="newbie", email="n@example.com", password=GOOD_PASSWORD
        ),
    )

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


def test_register_mixed_case_email_collides_with_lowercase_user(db: Session) -> None:
    settings_override(
        mode="server",
        auth={"registration_enabled": True, "registration_verify_email": False},
    )
    add_user(db, username="taken", email="bob@x.org", password=GOOD_PASSWORD)

    with pytest.raises(ConflictError):
        auth_service.register(
            db,
            RegisterRequest(
                username="fresh", email="Bob@X.org", password=GOOD_PASSWORD
            ),
        )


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


def test_the_signup_stores_no_raw_token(db: Session, smtp: FakeSmtp) -> None:
    _verifying()
    _signup(db)

    token = smtp.deliver_token()

    assert smtp.to("n@example.com")[0]["Subject"]
    _no_raw_token_stored(db, token)


def test_register_with_verification_but_no_smtp_is_refused(db: Session) -> None:
    _verifying()
    settings_override(auth={"smtp_host": None})

    with pytest.raises(UnavailableError):
        _signup(db)

    assert _pending_rows(db) == []


def test_register_with_verification_taken_username_is_409(db: Session) -> None:
    _verifying()
    add_user(db, username="newbie", email="other@example.com", password=GOOD_PASSWORD)

    with pytest.raises(ConflictError) as exc_info:
        _signup(db)

    assert exc_info.value.status_code == 409
    assert "Username is already taken" in str(exc_info.value)
    assert _pending_rows(db) == []


def test_register_with_verification_existing_email_gets_notice_and_no_row(
    db: Session,
) -> None:
    _verifying()
    add_user(db, username="bob", email="n@example.com", password=GOOD_PASSWORD)

    outcome = _signup(db)

    assert outcome.kind == "verify_sent"
    assert outcome.user is None
    _assert_one_queued(
        db, EmailTemplate.SIGNUP_ATTEMPT, None, recipient="n@example.com"
    )
    assert _pending_rows(db) == []


def test_register_with_verification_mixed_case_email_matches_existing_user(
    db: Session,
) -> None:
    _verifying()
    add_user(db, username="bob", email="bob@x.org", password=GOOD_PASSWORD)

    outcome = auth_service.register(
        db,
        RegisterRequest(username="fresh", email="Bob@X.org", password=GOOD_PASSWORD),
    )

    assert outcome.kind == "verify_sent"
    _assert_one_queued(db, EmailTemplate.SIGNUP_ATTEMPT, None, recipient="bob@x.org")
    assert _pending_rows(db) == []


def test_register_with_verification_matches_a_mixed_case_stored_email(
    db: Session,
) -> None:
    _verifying()
    add_user(db, username="alice", email="Alice@example.com", password=GOOD_PASSWORD)

    outcome = _signup(db, username="other", email="Alice@example.com")

    assert outcome.kind == "verify_sent"
    _assert_one_queued(
        db, EmailTemplate.SIGNUP_ATTEMPT, None, recipient="alice@example.com"
    )
    assert _pending_rows(db) == []


def test_confirm_refuses_a_signup_whose_email_is_stored_mixed_case(
    db: Session, smtp: FakeSmtp
) -> None:
    _verifying()
    _signup(db, email="alice@example.com")
    token = smtp.deliver_token()
    add_user(db, username="alice", email="Alice@example.com", password=GOOD_PASSWORD)

    with pytest.raises(auth_service.SignupConflictError):
        auth_service.confirm_signup(db, token, GOOD_PASSWORD)

    same_mailbox = select(func.count()).where(email_matches("alice@example.com"))
    assert db.scalar(same_mailbox.select_from(User)) == 1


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
    _signup(db, username="owner", password="owners-pass")
    # A second submission for the same address replaces the credentials.
    _signup(db, username="intruder", password="intruders-pass")

    with pytest.raises(auth_service.SignupPasswordMismatchError):
        auth_service.confirm_signup(db, smtp.deliver_token(), "owners-pass")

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
    add_user(
        db,
        username="admin",
        role=UserRole.ADMIN,
        email="admin@example.com",
        password=GOOD_PASSWORD,
    )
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
    add_user(
        db,
        username="admin",
        role=UserRole.ADMIN,
        email="admin@example.com",
        password=GOOD_PASSWORD,
    )
    _signup(db)
    token = smtp.deliver_token()

    registration = auth_service.confirm_signup(db, token, GOOD_PASSWORD)

    assert registration.user.status == UserStatus.ACTIVE
    assert [e.template for e in outbox(db)[0]] == [EmailTemplate.VERIFICATION]


@pytest.mark.parametrize("taken", ["username", "email"])
def test_confirm_loses_to_a_user_created_in_the_meantime(
    db: Session, smtp: FakeSmtp, taken: str
) -> None:
    _verifying()
    _signup(db)
    token = smtp.deliver_token()
    if taken == "username":
        add_user(
            db, username="newbie", email="else@example.com", password=GOOD_PASSWORD
        )
    else:
        add_user(db, username="someone", email="n@example.com", password=GOOD_PASSWORD)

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


def test_login_by_username(db: Session) -> None:
    add_user(db, username="alice", email="alice@example.com", password=GOOD_PASSWORD)

    user = auth_service.login(
        db, LoginRequest(identifier="alice", password=GOOD_PASSWORD)
    )

    assert user.username == "alice"
    assert user.last_login is not None


def test_login_by_email(db: Session) -> None:
    add_user(db, username="alice", email="alice@example.com", password=GOOD_PASSWORD)

    user = auth_service.login(
        db, LoginRequest(identifier="alice@example.com", password=GOOD_PASSWORD)
    )

    assert user.username == "alice"
    assert user.last_login is not None


def test_login_by_email_matches_a_mixed_case_stored_email(db: Session) -> None:
    add_user(db, username="alice", email="Alice@example.com", password=GOOD_PASSWORD)

    user = auth_service.login(
        db, LoginRequest(identifier="Alice@example.com", password=GOOD_PASSWORD)
    )

    assert user.username == "alice"


def test_login_unknown_and_wrong_password_are_identical(db: Session) -> None:
    add_user(db, username="alice", email="alice@example.com", password=GOOD_PASSWORD)

    with pytest.raises(UnauthenticatedError) as wrong_exc:
        auth_service.login(db, LoginRequest(identifier="alice", password="nope"))
    with pytest.raises(UnauthenticatedError) as missing_exc:
        auth_service.login(db, LoginRequest(identifier="ghost", password=GOOD_PASSWORD))

    assert wrong_exc.value.status_code == missing_exc.value.status_code == 401
    assert wrong_exc.value.detail == missing_exc.value.detail


def test_login_pending_with_correct_password_is_403_pending(db: Session) -> None:
    add_user(
        db,
        username="waiter",
        status=UserStatus.PENDING,
        email="w@example.com",
        password=GOOD_PASSWORD,
    )

    with pytest.raises(auth_service.AccountPendingError) as exc_info:
        auth_service.login(
            db, LoginRequest(identifier="waiter", password=GOOD_PASSWORD)
        )

    assert exc_info.value.status_code == 403
    assert exc_info.value.detail == "Your account is pending approval"


def test_login_pending_with_wrong_password_is_401(db: Session) -> None:
    add_user(
        db,
        username="waiter",
        status=UserStatus.PENDING,
        email="w@example.com",
        password=GOOD_PASSWORD,
    )

    with pytest.raises(UnauthenticatedError) as exc_info:
        auth_service.login(db, LoginRequest(identifier="waiter", password="nope"))

    assert exc_info.value.status_code == 401


def test_login_disabled_with_correct_password_is_403_disabled(db: Session) -> None:
    add_user(
        db,
        username="outcast",
        status=UserStatus.DISABLED,
        email="o@example.com",
        password=GOOD_PASSWORD,
    )

    with pytest.raises(auth_service.AccountDisabledError) as exc_info:
        auth_service.login(
            db, LoginRequest(identifier="outcast", password=GOOD_PASSWORD)
        )

    assert exc_info.value.status_code == 403
    assert exc_info.value.detail == "Your account is disabled"


def test_login_disabled_with_wrong_password_is_401(db: Session) -> None:
    add_user(
        db,
        username="outcast",
        status=UserStatus.DISABLED,
        email="o@example.com",
        password=GOOD_PASSWORD,
    )

    with pytest.raises(UnauthenticatedError) as exc_info:
        auth_service.login(db, LoginRequest(identifier="outcast", password="nope"))

    assert exc_info.value.status_code == 401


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
            db, user, "wrong", "brand-new-secret", keep_session_id=None
        )

    assert exc_info.value.status_code == 403
    assert user.password_hash == old_hash


def test_change_password_revokes_every_session_except_kept(
    db: Session, fake_session_store
) -> None:
    user = add_user(
        db, username="alice", email="alice@example.com", password=GOOD_PASSWORD
    )
    other_session = fake_session_store.create_session(user.id)
    kept_session = fake_session_store.create_session(user.id)

    auth_service.change_password(
        db,
        user,
        GOOD_PASSWORD,
        "brand-new-secret",
        keep_session_id=kept_session,
    )

    assert fake_session_store.get_user_id(other_session) is None
    assert fake_session_store.get_user_id(kept_session) == user.id


def test_change_password_commits_despite_a_transient_store_error(
    db: Session, fake_session_store, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = add_user(
        db, username="alice", email="alice@example.com", password=GOOD_PASSWORD
    )

    def _raise(*args: object, **kwargs: object) -> int:
        raise OSError

    monkeypatch.setattr(fake_session_store, "delete_user_sessions", _raise)

    auth_service.change_password(
        db, user, GOOD_PASSWORD, "brand-new-secret", keep_session_id=None
    )

    db.refresh(user)
    assert verify_password("brand-new-secret", user.password_hash)


# --- sign_out -----------------------------------------------------------------


def test_sign_out_with_no_session_is_a_noop(fake_session_store) -> None:
    session_id = fake_session_store.create_session(uuid.uuid4())

    auth_service.sign_out(None)

    assert fake_session_store.get_user_id(session_id) is not None


def test_sign_out_removes_the_session(fake_session_store) -> None:
    session_id = fake_session_store.create_session(uuid.uuid4())

    auth_service.sign_out(session_id)

    assert fake_session_store.get_user_id(session_id) is None
