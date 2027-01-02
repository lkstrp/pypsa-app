"""Sign-ins as rows: who a secret resolves to, for how long, and what ends it."""

from __future__ import annotations

import hashlib
import logging
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import event, select, update
from sqlalchemy.exc import OperationalError

from pypsa_app.backend.auth import sign_ins
from pypsa_app.backend.auth.authenticate import resolve_current_user
from pypsa_app.backend.database import db_now, get_engine, new_session
from pypsa_app.backend.models import SignIn, User, UserStatus
from tests.support.settings import settings_override
from tests.support.sign_ins import is_signed_in, sign_in
from tests.support.statements import captured_statements
from tests.support.users import GOOD_PASSWORD, add_user

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

_DAY = timedelta(days=1)
_SECOND = timedelta(seconds=1)


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    """Server mode, the only one that reads `auth.session_ttl`."""
    return {"mode": "server"}


@pytest.fixture
def user(db: Session) -> User:
    return add_user(db, username="alice", password=GOOD_PASSWORD)


def _age(db: Session, *, created: timedelta, used: timedelta) -> None:
    """Backdate every sign-in."""
    db.execute(
        update(SignIn).values(created_at=db_now(-created), last_used_at=db_now(-used))
    )
    db.commit()


def _rows(db: Session) -> list[SignIn]:
    db.expire_all()
    return list(db.scalars(select(SignIn)))


def test_the_secret_resolves_to_its_user_and_the_table_does_not_hold_it(
    db: Session, user: User
) -> None:
    secret = sign_in(user.id)

    with new_session() as other:
        assert sign_ins.find_user(other, secret).id == user.id
    (row,) = _rows(db)
    assert row.secret_hash == hashlib.sha256(secret.encode()).hexdigest()
    assert not is_signed_in(row.secret_hash)
    stored = [str(getattr(row, column.key)) for column in SignIn.__table__.columns]
    assert not any(secret in value for value in stored)


@pytest.mark.parametrize(
    ("created", "used", "valid"),
    [
        pytest.param(7 * _DAY, 7 * _DAY - 60 * _SECOND, True, id="used-in-time"),
        pytest.param(7 * _DAY, 7 * _DAY, False, id="unused-for-7-days"),
        pytest.param(29 * _DAY, _DAY, True, id="29-days-old"),
        pytest.param(30 * _DAY, _DAY, False, id="30-days-old"),
    ],
)
def test_a_sign_in_ends_by_disuse_and_by_age(
    db: Session, user: User, created: timedelta, used: timedelta, *, valid: bool
) -> None:
    secret = sign_in(user.id)
    _age(db, created=created, used=used)

    assert is_signed_in(secret) is valid


def test_a_ttl_above_30_days_does_not_extend_the_age(db: Session, user: User) -> None:
    settings_override(auth={"session_ttl": 90 * 86400})
    secret = sign_in(user.id)
    _age(db, created=30 * _DAY, used=_DAY)

    assert not is_signed_in(secret)


def test_a_shorter_ttl_ends_an_open_sign_in_at_once(db: Session, user: User) -> None:
    secret = sign_in(user.id)
    _age(db, created=2 * _DAY, used=timedelta(hours=2))
    assert is_signed_in(secret)

    settings_override(auth={"session_ttl": 3600})

    assert not is_signed_in(secret)


def test_the_first_half_of_the_ttl_costs_one_read_and_no_write(
    db: Session, user: User
) -> None:
    secret = sign_in(user.id)
    _age(db, created=3 * _DAY, used=3 * _DAY)

    with new_session() as other, captured_statements() as captured:
        assert sign_ins.find_user(other, secret) is not None

    assert len(captured.executed) == 1
    assert captured.executed[0][0].lstrip().startswith("SELECT")


def test_the_second_half_of_the_ttl_stamps_the_use_once(
    db: Session, user: User
) -> None:
    secret = sign_in(user.id)
    _age(db, created=4 * _DAY, used=4 * _DAY)
    before = _rows(db)[0].last_used_at

    with captured_statements() as captured:
        assert is_signed_in(secret)
        assert is_signed_in(secret)

    updates = [sql for sql, _ in captured.executed if sql.startswith("UPDATE")]
    assert len(updates) == 1
    (row,) = _rows(db)
    assert row.last_used_at - before > 3 * _DAY
    assert row.last_used_at - row.created_at > 3 * _DAY


def test_a_failing_stamp_is_logged_and_the_user_returned(
    db: Session,
    user: User,
    caplog: pytest.LogCaptureFixture,
) -> None:
    secret = sign_in(user.id)
    _age(db, created=4 * _DAY, used=4 * _DAY)

    def _refuse_updates(conn, cursor, statement, *_: object) -> None:
        if statement.startswith("UPDATE"):
            raise OperationalError(statement, {}, Exception("read-only"))

    engine = get_engine()
    event.listen(engine, "before_cursor_execute", _refuse_updates)
    try:
        with new_session() as other, caplog.at_level(logging.WARNING):
            assert sign_ins.find_user(other, secret).id == user.id
    finally:
        event.remove(engine, "before_cursor_execute", _refuse_updates)

    (record,) = [r for r in caplog.records if r.name == sign_ins.__name__]
    assert record.exc_info is not None
    assert record.user_id == str(user.id)


def test_no_sign_in_for_a_password_changed_since_the_check(
    db: Session, user: User
) -> None:
    checked = user.password_hash
    with new_session() as other:
        other.get(User, user.id).password_hash = "another-hash"
        other.commit()

    assert sign_ins.open_sign_in(db, user.id, checked) is None
    assert _rows(db) == []


@pytest.mark.parametrize("status", [UserStatus.DISABLED, UserStatus.PENDING])
def test_no_sign_in_for_an_inactive_user(
    db: Session, user: User, status: UserStatus
) -> None:
    with new_session() as other:
        other.get(User, user.id).status = status
        other.commit()

    assert sign_ins.open_sign_in(db, user.id, user.password_hash) is None
    assert _rows(db) == []


def test_no_sign_in_for_a_deleted_user(db: Session, user: User) -> None:
    user_id, checked = user.id, user.password_hash
    with new_session() as other:
        other.delete(other.get(User, user_id))
        other.commit()

    assert sign_ins.open_sign_in(db, user_id, checked) is None


def test_ending_one_sign_in_leaves_the_others(db: Session, user: User) -> None:
    first, second = sign_in(user.id), sign_in(user.id)

    sign_ins.end_sign_in(db, first)
    db.commit()

    assert not is_signed_in(first)
    assert is_signed_in(second)


def test_ending_a_users_sign_ins_leaves_other_users_in(db: Session, user: User) -> None:
    bob = add_user(db, username="bob", password=GOOD_PASSWORD)
    mine, theirs = [sign_in(user.id), sign_in(user.id)], sign_in(bob.id)

    assert sign_ins.end_user_sign_ins(db, user.id) == 2
    db.commit()

    assert not any(is_signed_in(secret) for secret in mine)
    assert is_signed_in(theirs)


def test_deleting_a_user_deletes_their_sign_ins(db: Session, user: User) -> None:
    sign_in(user.id)

    db.delete(user)
    db.commit()

    assert _rows(db) == []


def test_a_lookup_without_touch_resolves_but_does_not_stamp_the_use(
    db: Session, user: User
) -> None:
    secret = sign_in(user.id)
    _age(db, created=4 * _DAY, used=4 * _DAY)
    before = _rows(db)[0].last_used_at

    with new_session() as other:
        assert resolve_current_user(other, secret, touch=False).id == user.id

    assert _rows(db)[0].last_used_at == before
