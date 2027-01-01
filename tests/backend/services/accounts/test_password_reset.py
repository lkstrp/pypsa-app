"""Asking for a password reset link and using one, against the service functions."""

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from pypsa_app.backend.auth.password import verify_password
from pypsa_app.backend.database import db_now, new_session
from pypsa_app.backend.errors import ErrorCode, UnauthenticatedError, UnavailableError
from pypsa_app.backend.models import (
    EmailTemplate,
    Job,
    PasswordResetLink,
    User,
    UserStatus,
    utcnow,
)
from pypsa_app.backend.schemas.auth import LoginRequest, RegisterRequest
from pypsa_app.backend.services.accounts import auth as auth_service
from pypsa_app.backend.services.accounts import password_reset
from pypsa_app.backend.services.accounts import users as users_service
from pypsa_app.backend.services.accounts.password_attempts import PasswordAttempts
from pypsa_app.backend.services.accounts.password_reset import (
    ResetTokenInvalidError,
    redeem_password_reset,
    request_password_reset,
)
from tests.support.mail import FakeSmtp, outbox
from tests.support.races import at_the_first_rollback
from tests.support.settings import settings_override
from tests.support.sign_ins import is_signed_in, sign_in
from tests.support.users import GOOD_PASSWORD, add_admin, add_user, admin_user

_ADDRESS = "alice@example.com"
_NEW_PASSWORD = "chosen-through-the-mail"
_UNCOUNTED = PasswordAttempts(None)


@pytest.fixture(autouse=True)
def _smtp_on(db: Session) -> None:
    _configure(smtp=True)


def _configure(*, smtp: bool) -> None:
    settings_override(
        mode="server",
        auth={
            "smtp_host": "smtp.test" if smtp else None,
            "registration_enabled": True,
            "registration_verify_email": True,
        },
        app={"base_url": "http://app.test"},
    )


def _alice(db: Session, **overrides: object) -> User:
    account = {
        "username": "alice",
        "email": _ADDRESS,
        "password": GOOD_PASSWORD,
        "email_confirmed": True,
    }
    return add_user(db, **(account | overrides))


def _link(db: Session, smtp: FakeSmtp) -> str:
    """Ask for a link, deliver it and return its token."""
    request_password_reset(db, _ADDRESS)
    return smtp.deliver_token()


def _open_links(db: Session) -> int:
    db.rollback()
    return db.scalar(select(func.count()).select_from(PasswordResetLink))


def _assert_refused(db: Session, token: str) -> None:
    with pytest.raises(ResetTokenInvalidError) as refusal:
        redeem_password_reset(db, token, "never-to-be-stored")
    assert refusal.value.status_code == 422
    assert refusal.value.code == ErrorCode.PASSWORD_RESET_TOKEN_INVALID


def _login(db: Session, password: str) -> None:
    auth_service.login(
        db, LoginRequest(identifier="alice", password=password), _UNCOUNTED
    )


def _sign_up(db: Session, name: str) -> None:
    auth_service.register(
        db, RegisterRequest(username=name, email=_ADDRESS, password=GOOD_PASSWORD)
    )


# --- asking -------------------------------------------------------------------


def test_the_fourth_request_in_an_hour_queues_nothing(
    db: Session, smtp: FakeSmtp
) -> None:
    _alice(db)
    for _ in range(3):
        request_password_reset(db, _ADDRESS)
    smtp.drain()

    request_password_reset(db, _ADDRESS)

    assert smtp.drain() == 0
    assert len(smtp.sent) == len(outbox(db)[0]) == 3


def test_a_request_above_the_limit_wakes_only_the_waiting_reset_mails(
    db: Session, smtp: FakeSmtp
) -> None:
    _alice(db)
    _sign_up(db, "newbie")
    for _ in range(3):
        request_password_reset(db, _ADDRESS)
    db.execute(update(Job).values(run_after=db_now(timedelta(hours=5))))
    db.commit()
    assert smtp.drain() == 0

    request_password_reset(db, _ADDRESS)

    assert smtp.drain() == 3
    assert smtp.subjects() == ["Choose a new password"] * 3


def test_sign_up_tries_do_not_block_a_reset(db: Session, smtp: FakeSmtp) -> None:
    _alice(db)
    for number in range(3):
        _sign_up(db, f"newbie{number}")
    smtp.drain()
    smtp.sent.clear()

    request_password_reset(db, _ADDRESS)

    smtp.drain()
    assert smtp.subjects() == ["Choose a new password"]


def test_reset_mails_do_not_block_a_sign_up_mail(db: Session) -> None:
    add_admin(db)
    for _ in range(3):
        request_password_reset(db, _ADDRESS)

    _sign_up(db, "newbie")

    templates = [row.template for row in outbox(db)[0]]
    assert templates.count(EmailTemplate.VERIFICATION) == 1


@pytest.mark.parametrize("known", [True, False], ids=["known", "unknown"])
def test_without_a_mail_server_every_request_is_503(
    db: Session, *, known: bool
) -> None:
    _configure(smtp=False)
    if known:
        _alice(db)

    with pytest.raises(UnavailableError, match="administrator"):
        request_password_reset(db, _ADDRESS)

    assert outbox(db) == ([], [])


# --- using a link -------------------------------------------------------------


def test_a_link_sets_the_password_once_and_ends_every_sign_in(
    db: Session, smtp: FakeSmtp, caplog: pytest.LogCaptureFixture
) -> None:
    alice = _alice(db)
    user_id = str(alice.id)
    old = [sign_in(alice.id), sign_in(alice.id)]
    token = _link(db, smtp)
    caplog.set_level(logging.INFO)
    caplog.clear()

    redeem_password_reset(db, token, _NEW_PASSWORD)

    (record,) = [r for r in caplog.records if r.name == password_reset.__name__]
    assert record.user_id == user_id
    assert token not in caplog.text
    assert not any(is_signed_in(secret) for secret in old)
    with pytest.raises(UnauthenticatedError):
        _login(db, GOOD_PASSWORD)
    _login(db, _NEW_PASSWORD)
    _assert_refused(db, token)


def test_a_link_ends_after_an_hour(db: Session, smtp: FakeSmtp) -> None:
    alice = _alice(db)
    token = _link(db, smtp)
    row = db.scalars(select(PasswordResetLink)).one()
    assert row.expires_at <= utcnow() + timedelta(hours=1)
    # As if it had been sent 61 minutes ago.
    row.expires_at -= timedelta(minutes=61)
    db.commit()

    _assert_refused(db, token)

    db.refresh(alice)
    assert verify_password(GOOD_PASSWORD, alice.password_hash)


@pytest.mark.parametrize("used", [0, 1], ids=["older", "newer"])
def test_two_links_both_work_until_one_is_used(
    db: Session, smtp: FakeSmtp, used: int
) -> None:
    alice = _alice(db)
    tokens = [_link(db, smtp), _link(db, smtp)]

    redeem_password_reset(db, tokens[used], _NEW_PASSWORD)

    _assert_refused(db, tokens[1 - used])
    db.refresh(alice)
    assert verify_password(_NEW_PASSWORD, alice.password_hash)


def test_an_unknown_token_is_refused(db: Session) -> None:
    _assert_refused(db, "nobody-has-this")


def test_two_parallel_uses_change_the_password_once(
    db: Session, smtp: FakeSmtp
) -> None:
    alice = _alice(db)
    token = _link(db, smtp)
    looked_up = threading.Barrier(2)
    passwords = ["first-new-password", "second-new-password"]

    def _redeem(password: str) -> None:
        with new_session() as session:
            at_the_first_rollback(session, lambda: looked_up.wait(timeout=30))
            redeem_password_reset(session, token, password)

    with ThreadPoolExecutor(2) as pool:
        uses = [pool.submit(_redeem, password) for password in passwords]
        errors = [use.exception(timeout=60) for use in uses]

    assert not looked_up.broken
    assert errors.count(None) == 1
    (refusal,) = [e for e in errors if e is not None]
    assert isinstance(refusal, ResetTokenInvalidError)
    db.refresh(alice)
    assert verify_password(passwords[errors.index(None)], alice.password_hash)


def test_a_disabling_that_overtakes_the_look_up_wins(
    db: Session, smtp: FakeSmtp
) -> None:
    alice = _alice(db)
    token = _link(db, smtp)
    user_id = alice.id

    def _disable() -> None:
        with new_session() as other:
            users_service.disable_user(
                other, other.get_one(User, user_id), actor=admin_user(other)
            )

    with new_session() as session:
        at_the_first_rollback(session, _disable)
        _assert_refused(session, token)

    db.rollback()
    db.refresh(alice)
    assert verify_password(GOOD_PASSWORD, alice.password_hash)


def test_a_failing_commit_changes_nothing(
    db: Session, smtp: FakeSmtp, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice = _alice(db)
    secret = sign_in(alice.id)
    token = _link(db, smtp)

    def _fail() -> None:
        raise OSError("commit failed")

    with monkeypatch.context() as patched:
        patched.setattr(db, "commit", _fail)
        with pytest.raises(OSError, match="commit failed"):
            redeem_password_reset(db, token, _NEW_PASSWORD)
    db.rollback()

    assert verify_password(GOOD_PASSWORD, alice.password_hash)
    assert is_signed_in(secret)
    redeem_password_reset(db, token, _NEW_PASSWORD)


def test_a_sent_link_works_after_the_mail_server_is_turned_off(
    db: Session, smtp: FakeSmtp
) -> None:
    _alice(db)
    token = _link(db, smtp)
    _configure(smtp=False)

    redeem_password_reset(db, token, _NEW_PASSWORD)

    _login(db, _NEW_PASSWORD)


# --- what ends a link ---------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"email": "new@example.com"},
        {"email": None},
        {"email_confirmed": False},
        {"status": UserStatus.PENDING},
    ],
    ids=["changed-address", "no-address", "unconfirmed", "waiting"],
)
def test_a_changed_account_ends_the_link(
    db: Session, smtp: FakeSmtp, change: dict[str, object]
) -> None:
    alice = _alice(db)
    token = _link(db, smtp)
    for column, value in change.items():
        setattr(alice, column, value)
    db.commit()

    _assert_refused(db, token)


def test_enabling_the_account_again_does_not_bring_the_link_back(
    db: Session, smtp: FakeSmtp
) -> None:
    alice = _alice(db)
    token = _link(db, smtp)
    admin = admin_user(db)

    users_service.disable_user(db, alice, actor=admin)
    assert _open_links(db) == 0
    users_service.enable_user(db, alice, actor=admin)

    _assert_refused(db, token)


def test_a_password_change_ends_the_link(db: Session, smtp: FakeSmtp) -> None:
    alice = _alice(db)
    token = _link(db, smtp)

    auth_service.change_password(
        db, alice, GOOD_PASSWORD, "brand-new-secret", attempts=_UNCOUNTED
    )

    _assert_refused(db, token)


def test_an_admins_reset_ends_only_the_links_of_that_account(
    db: Session, smtp: FakeSmtp
) -> None:
    alice = _alice(db)
    add_user(db, email="bob@example.com", email_confirmed=True)
    token = _link(db, smtp)
    request_password_reset(db, "bob@example.com")
    bobs = smtp.deliver_token()

    users_service.reset_password(db, alice, _NEW_PASSWORD, actor=admin_user(db))

    _assert_refused(db, token)
    redeem_password_reset(db, bobs, _NEW_PASSWORD)
