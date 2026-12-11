"""Unit tests for the auth service: setup, register, login, sign-out, password change.

Calls the service functions directly against the `db` world's migrated
session (no routers). The HTTP behavior these functions drive is covered
end-to-end by tests/backend/api/routes/test_auth_routes.py.
"""

import uuid
from datetime import timedelta

import pytest
from argon2 import PasswordHasher
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pypsa_app.backend.auth.password import hash_password, verify_password
from pypsa_app.backend.errors import (
    ConflictError,
    ErrorCode,
    ForbiddenError,
    UnauthenticatedError,
    UnavailableError,
)
from pypsa_app.backend.models import (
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
from pypsa_app.backend.services.accounts import email as email_service
from tests.support.settings import settings_override

GOOD_PASSWORD = "correct-horse"


def _seed_user(
    db: Session,
    username: str,
    *,
    password: str | None = GOOD_PASSWORD,
    role: UserRole = UserRole.MEMBER,
    status: UserStatus = UserStatus.ACTIVE,
    email: str | None = None,
) -> User:
    user = User(
        username=username,
        email=email,
        password_hash=hash_password(password) if password else None,
        role=role,
        status=status,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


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
    settings_override(mode="server", auth_registration_enabled=False)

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
        auth_registration_enabled=True,
        auth_registration_verify_email=False,
        auth_registration_approval=True,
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
    settings_override(
        mode="server",
        auth_registration_enabled=True,
        auth_registration_verify_email=False,
        auth_registration_approval=False,
    )

    result = auth_service.register(
        db,
        RegisterRequest(
            username="newbie", email="n@example.com", password=GOOD_PASSWORD
        ),
    )

    assert result.user.status == UserStatus.ACTIVE
    assert result.admin_emails == []


def test_register_duplicate_username_is_409(db: Session) -> None:
    settings_override(
        mode="server",
        auth_registration_enabled=True,
        auth_registration_verify_email=False,
    )
    _seed_user(db, "taken", email="taken@example.com")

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
        auth_registration_enabled=True,
        auth_registration_verify_email=False,
    )
    _seed_user(db, "taken", email="dup@example.com")

    with pytest.raises(ConflictError) as exc_info:
        auth_service.register(
            db,
            RegisterRequest(
                username="fresh", email="dup@example.com", password=GOOD_PASSWORD
            ),
        )

    assert exc_info.value.status_code == 409


def test_register_returns_admin_emails_string_only(db: Session) -> None:
    settings_override(
        mode="server",
        auth_registration_enabled=True,
        auth_registration_verify_email=False,
    )
    _seed_user(db, "boss", role=UserRole.ADMIN, email="boss@example.com")
    _seed_user(db, "mute-admin", role=UserRole.ADMIN, email=None)

    result = auth_service.register(
        db,
        RegisterRequest(
            username="newbie", email="n@example.com", password=GOOD_PASSWORD
        ),
    )

    assert result.admin_emails == ["boss@example.com"]


def test_register_with_no_admin_emails_is_empty(db: Session) -> None:
    """The seeded system admin has no email, so no admins have one here."""
    settings_override(
        mode="server",
        auth_registration_enabled=True,
        auth_registration_verify_email=False,
    )

    result = auth_service.register(
        db,
        RegisterRequest(
            username="newbie", email="n@example.com", password=GOOD_PASSWORD
        ),
    )

    assert result.admin_emails == []


def test_register_mixed_case_email_collides_with_lowercase_user(db: Session) -> None:
    settings_override(
        mode="server",
        auth_registration_enabled=True,
        auth_registration_verify_email=False,
    )
    _seed_user(db, "taken", email="bob@x.org")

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
        auth_registration_enabled=True,
        auth_registration_verify_email=True,
        auth_registration_approval=approval,
        smtp_host="smtp.test",
        base_url="http://app.test",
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


def _token_of(outcome: auth_service.RegisterOutcome) -> str:
    ((send, args),) = outcome.mails
    assert send is email_service.send_verification_email
    return args[2].split("token=")[1]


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
    ((send, args),) = outcome.mails
    assert send is email_service.send_verification_email
    assert args[:2] == ("n@example.com", "newbie")
    assert args[2].startswith("http://app.test/verify?token=")


def test_register_with_verification_but_no_smtp_is_refused(db: Session) -> None:
    _verifying()
    settings_override(smtp_host=None)

    with pytest.raises(UnavailableError):
        _signup(db)

    assert _pending_rows(db) == []


def test_register_with_verification_taken_username_is_409(db: Session) -> None:
    _verifying()
    _seed_user(db, "newbie", email="other@example.com")

    with pytest.raises(ConflictError) as exc_info:
        _signup(db)

    assert exc_info.value.status_code == 409
    assert "Username is already taken" in str(exc_info.value)
    assert _pending_rows(db) == []


def test_register_with_verification_existing_email_gets_notice_and_no_row(
    db: Session,
) -> None:
    _verifying()
    _seed_user(db, "bob", email="n@example.com")

    outcome = _signup(db)

    assert outcome.kind == "verify_sent"
    assert outcome.user is None
    assert outcome.mails == [
        (email_service.send_signup_attempt_email, ("n@example.com",))
    ]
    assert _pending_rows(db) == []


def test_register_with_verification_mixed_case_email_matches_existing_user(
    db: Session,
) -> None:
    _verifying()
    _seed_user(db, "bob", email="bob@x.org")

    outcome = auth_service.register(
        db,
        RegisterRequest(username="fresh", email="Bob@X.org", password=GOOD_PASSWORD),
    )

    assert outcome.mails == [(email_service.send_signup_attempt_email, ("bob@x.org",))]
    assert _pending_rows(db) == []


def test_register_with_verification_matches_a_mixed_case_stored_email(
    db: Session,
) -> None:
    _verifying()
    _seed_user(db, "alice", email="Alice@example.com")

    outcome = _signup(db, username="other", email="Alice@example.com")

    assert outcome.mails == [
        (email_service.send_signup_attempt_email, ("alice@example.com",))
    ]
    assert _pending_rows(db) == []


def test_confirm_refuses_a_signup_whose_email_is_stored_mixed_case(
    db: Session,
) -> None:
    _verifying()
    token = _token_of(_signup(db, email="alice@example.com"))
    _seed_user(db, "alice", email="Alice@example.com")

    with pytest.raises(auth_service.SignupConflictError):
        auth_service.confirm_signup(db, token, GOOD_PASSWORD)

    same_mailbox = select(func.count()).where(email_matches("alice@example.com"))
    assert db.scalar(same_mailbox.select_from(User)) == 1


def test_reregistering_replaces_the_row_and_the_old_token_fails(db: Session) -> None:
    _verifying()
    first = _signup(db, username="first")
    second = _signup(db, username="second")

    (row,) = _pending_rows(db)
    assert row.username == "second"
    with pytest.raises(auth_service.VerificationTokenInvalidError):
        auth_service.confirm_signup(db, _token_of(first), GOOD_PASSWORD)
    registration = auth_service.confirm_signup(db, _token_of(second), GOOD_PASSWORD)
    assert registration.user.username == "second"


def test_confirm_needs_the_password_the_signup_chose(db: Session) -> None:
    _verifying()
    _signup(db, username="owner", password="owners-pass")
    # A second submission for the same address replaces the credentials.
    latest = _signup(db, username="intruder", password="intruders-pass")

    with pytest.raises(auth_service.SignupPasswordMismatchError):
        auth_service.confirm_signup(db, _token_of(latest), "owners-pass")

    assert db.scalar(select(User).where(email_matches("n@example.com"))) is None
    assert len(_pending_rows(db)) == 1


def test_expired_token_is_refused_and_the_row_cleaned_up(db: Session) -> None:
    _verifying()
    token = _token_of(_signup(db))
    (row,) = _pending_rows(db)
    row.expires_at = utcnow() - timedelta(seconds=1)
    db.commit()

    with pytest.raises(auth_service.VerificationTokenInvalidError) as exc_info:
        auth_service.confirm_signup(db, token, GOOD_PASSWORD)

    assert exc_info.value.status_code == 422
    assert exc_info.value.code == ErrorCode.VERIFICATION_TOKEN_INVALID
    assert _pending_rows(db) == []


def test_token_works_one_time(db: Session) -> None:
    _verifying()
    token = _token_of(_signup(db))

    auth_service.confirm_signup(db, token, GOOD_PASSWORD)

    with pytest.raises(auth_service.VerificationTokenInvalidError):
        auth_service.confirm_signup(db, token, GOOD_PASSWORD)
    assert _pending_rows(db) == []


def test_confirm_creates_a_pending_user_and_names_admins_when_approval_is_on(
    db: Session,
) -> None:
    _verifying(approval=True)
    _seed_user(db, "boss", role=UserRole.ADMIN, email="boss@example.com")
    token = _token_of(_signup(db))

    registration = auth_service.confirm_signup(db, token, GOOD_PASSWORD)

    assert registration.user.status == UserStatus.PENDING
    assert registration.user.email == "n@example.com"
    assert registration.admin_emails == ["boss@example.com"]
    assert _pending_rows(db) == []
    assert verify_password(GOOD_PASSWORD, registration.user.password_hash or "")


def test_confirm_creates_an_active_user_without_admin_emails_when_approval_is_off(
    db: Session,
) -> None:
    _verifying(approval=False)
    _seed_user(db, "boss", role=UserRole.ADMIN, email="boss@example.com")
    token = _token_of(_signup(db))

    registration = auth_service.confirm_signup(db, token, GOOD_PASSWORD)

    assert registration.user.status == UserStatus.ACTIVE
    assert registration.admin_emails == []


@pytest.mark.parametrize("taken", ["username", "email"])
def test_confirm_loses_to_a_user_created_in_the_meantime(
    db: Session, taken: str
) -> None:
    _verifying()
    token = _token_of(_signup(db))
    if taken == "username":
        _seed_user(db, "newbie", email="else@example.com")
    else:
        _seed_user(db, "someone", email="n@example.com")

    with pytest.raises(auth_service.SignupConflictError) as exc_info:
        auth_service.confirm_signup(db, token, GOOD_PASSWORD)

    assert exc_info.value.status_code == 409
    assert exc_info.value.code == ErrorCode.SIGNUP_CONFLICT
    assert _pending_rows(db) == []


def test_resend_rotates_the_token_so_the_old_one_fails(db: Session) -> None:
    _verifying()
    old = _token_of(_signup(db))

    outcome = auth_service.resend_verification(db, "N@Example.com")

    ((send, (email, username, link)),) = outcome.mails
    assert send is email_service.send_verification_email
    assert (email, username) == ("n@example.com", "newbie")
    assert link.startswith("http://app.test/verify?token=")
    new = link.split("token=")[1]
    assert new != old
    with pytest.raises(auth_service.VerificationTokenInvalidError):
        auth_service.confirm_signup(db, old, GOOD_PASSWORD)
    assert auth_service.confirm_signup(db, new, GOOD_PASSWORD).user.username == "newbie"


def test_resend_for_an_unknown_email_is_none(db: Session) -> None:
    _verifying()

    assert auth_service.resend_verification(db, "nobody@example.com").mails == []


# --- login ------------------------------------------------------------------


def test_login_by_username(db: Session) -> None:
    _seed_user(db, "alice", email="alice@example.com")

    user = auth_service.login(
        db, LoginRequest(identifier="alice", password=GOOD_PASSWORD)
    )

    assert user.username == "alice"
    assert user.last_login is not None


def test_login_by_email(db: Session) -> None:
    _seed_user(db, "alice", email="alice@example.com")

    user = auth_service.login(
        db, LoginRequest(identifier="alice@example.com", password=GOOD_PASSWORD)
    )

    assert user.username == "alice"
    assert user.last_login is not None


def test_login_by_email_not_shadowed_by_username_equal_to_it(db: Session) -> None:
    # The squatter is inserted first so a first-row lookup would pick it.
    _seed_user(
        db, "victim@example.com", password="squatter-password", email="s@example.com"
    )
    victim = _seed_user(db, "victim", email="victim@example.com")

    user = auth_service.login(
        db, LoginRequest(identifier="victim@example.com", password=GOOD_PASSWORD)
    )

    assert user.id == victim.id


def test_login_by_username_equal_to_other_email_still_works(db: Session) -> None:
    squatter = _seed_user(
        db, "victim@example.com", password="squatter-password", email="s@example.com"
    )
    _seed_user(db, "victim", email="victim@example.com")

    user = auth_service.login(
        db,
        LoginRequest(identifier="victim@example.com", password="squatter-password"),
    )

    assert user.id == squatter.id


def test_login_by_email_matches_a_mixed_case_stored_email(db: Session) -> None:
    _seed_user(db, "alice", email="Alice@example.com")

    user = auth_service.login(
        db, LoginRequest(identifier="Alice@example.com", password=GOOD_PASSWORD)
    )

    assert user.username == "alice"


def test_login_unknown_and_wrong_password_are_identical(db: Session) -> None:
    _seed_user(db, "alice", email="alice@example.com")

    with pytest.raises(UnauthenticatedError) as wrong_exc:
        auth_service.login(db, LoginRequest(identifier="alice", password="nope"))
    with pytest.raises(UnauthenticatedError) as missing_exc:
        auth_service.login(db, LoginRequest(identifier="ghost", password=GOOD_PASSWORD))

    assert wrong_exc.value.status_code == missing_exc.value.status_code == 401
    assert wrong_exc.value.detail == missing_exc.value.detail


@pytest.mark.parametrize(
    ("identifier", "password"),
    [
        ("ghost", GOOD_PASSWORD),
        ("alice", "nope"),
        ("alice", GOOD_PASSWORD),
        ("victim@example.com", "nope"),
        ("victim@example.com", GOOD_PASSWORD),
        ("victim@example.com", "squatter-password"),
    ],
)
def test_login_runs_the_same_number_of_hash_checks(
    db: Session, monkeypatch: pytest.MonkeyPatch, identifier: str, password: str
) -> None:
    # A collision between one account's email and another's username must not
    # be measurable from how many hashes a login attempt verifies.
    _seed_user(db, "alice", email="alice@example.com")
    _seed_user(
        db, "victim@example.com", password="squatter-password", email="s@example.com"
    )
    _seed_user(db, "victim", email="victim@example.com")
    calls: list[str] = []
    real_verify = PasswordHasher.verify

    def counting_verify(self: PasswordHasher, digest: str, password: str) -> bool:
        calls.append(digest)
        return real_verify(self, digest, password)

    monkeypatch.setattr(PasswordHasher, "verify", counting_verify)

    try:
        auth_service.login(db, LoginRequest(identifier=identifier, password=password))
    except UnauthenticatedError:
        pass

    assert len(calls) == auth_service._LOGIN_HASH_CHECKS


def test_login_pending_with_correct_password_is_403_pending(db: Session) -> None:
    _seed_user(db, "waiter", status=UserStatus.PENDING, email="w@example.com")

    with pytest.raises(auth_service.AccountPendingError) as exc_info:
        auth_service.login(
            db, LoginRequest(identifier="waiter", password=GOOD_PASSWORD)
        )

    assert exc_info.value.status_code == 403
    assert exc_info.value.detail == "Your account is pending approval"


def test_login_pending_with_wrong_password_is_401(db: Session) -> None:
    _seed_user(db, "waiter", status=UserStatus.PENDING, email="w@example.com")

    with pytest.raises(UnauthenticatedError) as exc_info:
        auth_service.login(db, LoginRequest(identifier="waiter", password="nope"))

    assert exc_info.value.status_code == 401


def test_login_disabled_with_correct_password_is_403_disabled(db: Session) -> None:
    _seed_user(db, "outcast", status=UserStatus.DISABLED, email="o@example.com")

    with pytest.raises(auth_service.AccountDisabledError) as exc_info:
        auth_service.login(
            db, LoginRequest(identifier="outcast", password=GOOD_PASSWORD)
        )

    assert exc_info.value.status_code == 403
    assert exc_info.value.detail == "Your account is disabled"


def test_login_disabled_with_wrong_password_is_401(db: Session) -> None:
    _seed_user(db, "outcast", status=UserStatus.DISABLED, email="o@example.com")

    with pytest.raises(UnauthenticatedError) as exc_info:
        auth_service.login(db, LoginRequest(identifier="outcast", password="nope"))

    assert exc_info.value.status_code == 401


# --- change_password ---------------------------------------------------------


def test_change_password_wrong_current_raises_403_and_keeps_hash(
    db: Session,
) -> None:
    user = _seed_user(db, "alice", email="alice@example.com")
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
    user = _seed_user(db, "alice", email="alice@example.com")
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
    user = _seed_user(db, "alice", email="alice@example.com")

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
