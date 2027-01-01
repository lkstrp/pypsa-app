"""Wallets, the monthly top-up and the budget gate."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import BudgetExhaustedError
from pypsa_app.backend.models import (
    LedgerEntry,
    LedgerKind,
    User,
    UserRole,
    Wallet,
    utcnow,
)
from pypsa_app.backend.services.accounts.creation import add_account
from pypsa_app.backend.services.metering.ledger import balance
from pypsa_app.backend.services.metering.wallets import (
    admit,
    check_credit,
    format_amount,
    grant,
    overdrawn,
    top_up,
    top_up_due,
    update_wallet,
    wallet_for,
)
from tests.support.settings import settings_override
from tests.support.statements import captured_statements
from tests.support.users import add_user, signup_credits
from tests.support.worlds import *  # noqa: F403

JAN = datetime(2026, 1, 15, 12, tzinfo=UTC)
FEB = datetime(2026, 2, 1, tzinfo=UTC)


def _server(**overrides: object) -> None:
    settings_override(mode="server", **overrides)


def _rows(db: Session, kind: LedgerKind) -> list[LedgerEntry]:
    return list(db.scalars(select(LedgerEntry).where(LedgerEntry.kind == kind)))


def _spend(db: Session, user, micros: int) -> None:
    db.add(LedgerEntry(user_id=user.id, kind=LedgerKind.USAGE, amount=-micros))
    db.commit()


@pytest.mark.parametrize(
    ("default", "credit", "topups"),
    [(5, 5_000_000, [5_000_000]), (None, None, [])],
    ids=["default-set", "no-default"],
)
def test_creation_seeds_the_default_and_tops_up_once(
    db: Session, default: int | None, credit: int | None, topups: list[int]
) -> None:
    _server(billing={"default_monthly_credit": default})
    user = add_user(db)
    wallet = wallet_for(db, user.id)
    again = wallet_for(db, user.id)
    db.commit()
    assert again.id == wallet.id
    assert wallet.monthly_credit == credit
    assert wallet.no_limit is False
    assert [r.amount for r in _rows(db, LedgerKind.TOPUP)] == topups
    assert balance(db, user.id) == sum(topups)


def test_a_second_top_up_in_the_month_writes_nothing_and_the_next_month_refills(
    db: Session,
) -> None:
    user = add_user(db)
    wallet = wallet_for(db, user.id)
    update_wallet(db, user.id, {"monthly_credit": 10_000_000})
    assert top_up(db, wallet, JAN) is not None
    assert top_up(db, wallet, JAN) is None
    db.commit()
    _spend(db, user, 4_000_000)
    assert top_up(db, wallet, FEB) is not None
    db.commit()
    assert [r.amount for r in _rows(db, LedgerKind.TOPUP)] == [10_000_000, 4_000_000]
    assert balance(db, user.id) == 10_000_000


def test_a_balance_above_the_credit_writes_nothing(db: Session) -> None:
    user = add_user(db)
    wallet = wallet_for(db, user.id)
    update_wallet(db, user.id, {"monthly_credit": 1_000_000})
    grant(db, user.id, 5_000_000, actor_id=user.id, note="x")
    assert top_up(db, wallet, JAN) is None
    assert _rows(db, LedgerKind.TOPUP) == []


def test_top_up_due_tops_up_only_wallets_behind(db: Session) -> None:
    a, b, c = add_user(db), add_user(db), add_user(db)
    for u in (a, b, c):
        wallet_for(db, u.id)
    update_wallet(db, a.id, {"monthly_credit": 3_000_000})
    update_wallet(db, b.id, {"monthly_credit": 3_000_000})
    db.commit()
    assert top_up_due(db, JAN) == 2
    assert top_up_due(db, JAN) == 0
    assert balance(db, c.id) == 0
    assert db.scalar(select(Wallet.topup_month).where(Wallet.user_id == a.id)) == (
        JAN.date().replace(day=1)
    )


def test_a_grant_adds_to_the_balance(db: Session) -> None:
    admin, user = add_user(db), add_user(db)
    entry = grant(db, user.id, 2_500_000, actor_id=admin.id, note="beta")
    assert entry.kind == LedgerKind.GRANT
    assert entry.detail == {"by": str(admin.id), "note": "beta"}
    assert balance(db, user.id) == 2_500_000


def test_update_wallet_sets_and_clears_fields(db: Session) -> None:
    user = add_user(db)
    update_wallet(db, user.id, {"monthly_credit": 1_000_000, "no_limit": True})
    wallet = wallet_for(db, user.id)
    assert (wallet.monthly_credit, wallet.no_limit) == (1_000_000, True)
    update_wallet(db, user.id, {"monthly_credit": None})
    assert (wallet.monthly_credit, wallet.no_limit) == (None, True)


@pytest.mark.parametrize("spent", [0, 1_230_000])
def test_admit_refuses_at_zero_and_below(db: Session, spent: int) -> None:
    _server(billing={"enabled": True})
    user = add_user(db)
    _spend(db, user, spent)
    with pytest.raises(BudgetExhaustedError) as err:
        admit(db, user)
    assert err.value.status_code == 402
    assert format_amount(-spent) in err.value.detail


def test_admit_refuses_an_admin_at_zero(db: Session) -> None:
    _server(billing={"enabled": True})
    with pytest.raises(BudgetExhaustedError):
        admit(db, add_user(db, role=UserRole.ADMIN))


def test_admit_passes_with_billing_off_or_with_credit(db: Session) -> None:
    _server(billing={"enabled": False})
    admit(db, add_user(db))
    _server(billing={"enabled": True})
    funded = add_user(db)
    grant(db, funded.id, 1, actor_id=funded.id, note="x")
    admit(db, funded)


def _sign_up(db: Session, username: str = "newbie") -> User:
    user = User(username=username)
    add_account(db, user)
    db.commit()
    return user


@pytest.mark.parametrize(
    "billing",
    [
        {"enabled": False, "signup_credit": 10},
        {"enabled": True, "signup_credit": None},
        {"enabled": True, "signup_credit": 0},
        {"enabled": True, "signup_credit": 1e-7},
    ],
    ids=["billing-off", "unset", "zero", "below-one-micro-unit"],
)
def test_no_signup_credit_is_booked(db: Session, billing: dict[str, object]) -> None:
    _server(billing=billing)
    _sign_up(db)
    assert db.scalars(select(LedgerEntry)).all() == []


def test_the_signup_credit_alone_admits_a_new_account(db: Session) -> None:
    _server(billing={"enabled": True, "signup_credit": 10})
    admit(db, _sign_up(db, "funded"))
    _server(billing={"enabled": True, "signup_credit": None})
    with pytest.raises(BudgetExhaustedError):
        admit(db, _sign_up(db, "empty"))


def test_a_signup_credit_above_the_allowance_is_refilled_only_next_month(
    db: Session,
) -> None:
    _server(billing={"enabled": True, "signup_credit": 10, "default_monthly_credit": 5})
    user = _sign_up(db)
    wallet = wallet_for(db, user.id)
    db.commit()
    assert balance(db, user.id) == 10_000_000

    _spend(db, user, 10_000_000)
    now = utcnow()
    assert top_up(db, wallet, now) is None
    db.commit()
    assert balance(db, user.id) == 0

    next_month = (now.replace(day=1) + timedelta(days=32)).replace(day=1)
    assert top_up(db, wallet, next_month) is not None
    db.commit()
    assert balance(db, user.id) == 5_000_000


def test_a_signup_credit_below_the_allowance_starts_at_the_allowance(
    db: Session,
) -> None:
    _server(billing={"enabled": True, "signup_credit": 3, "default_monthly_credit": 5})
    user = _sign_up(db)
    wallet_for(db, user.id)
    db.commit()
    assert balance(db, user.id) == 5_000_000


@pytest.mark.parametrize(
    ("before", "booked"),
    [
        ({"enabled": True, "signup_credit": 10}, [10_000_000]),
        ({"enabled": False, "signup_credit": 20}, []),
    ],
    ids=["amount-changed", "billing-switched-on"],
)
def test_a_settings_change_leaves_existing_accounts_as_they_are(
    db: Session, before: dict[str, object], booked: list[int]
) -> None:
    _server(billing=before)
    user = _sign_up(db)

    _server(billing={"enabled": True, "signup_credit": 20})
    wallet_for(db, user.id)
    top_up_due(db, FEB)

    assert [amount for _, amount in signup_credits(db)] == booked
    assert balance(db, user.id) == sum(booked)


@pytest.mark.parametrize("spent", [0, 1_230_000])
async def test_check_credit_refuses_as_admit_does(
    engine_db: Session, spent: int
) -> None:
    _server(billing={"enabled": True})
    user = add_user(engine_db)
    _spend(engine_db, user, spent)
    with pytest.raises(BudgetExhaustedError) as admitted:
        admit(engine_db, user)
    engine_db.commit()
    with pytest.raises(BudgetExhaustedError) as checked:
        await check_credit(user.id)
    assert checked.value.detail == admitted.value.detail


async def test_check_credit_passes_with_credit_or_no_limit_off_the_loop(
    engine_db: Session,
) -> None:
    _server(billing={"enabled": True})
    funded, unlimited = add_user(engine_db), add_user(engine_db)
    grant(engine_db, funded.id, 1, actor_id=funded.id, note="x")
    update_wallet(engine_db, unlimited.id, {"no_limit": True})
    _spend(engine_db, unlimited, 1)
    funded_id, unlimited_id = funded.id, unlimited.id
    engine_db.commit()
    with captured_statements() as statements:
        await check_credit(funded_id)
        await check_credit(unlimited_id)
    assert statements.executions
    assert {e.on_loop for e in statements.executions} == {False}


async def test_check_credit_reads_nothing_with_billing_off(engine_db: Session) -> None:
    _server(billing={"enabled": False})
    user_id = add_user(engine_db).id
    with captured_statements() as statements:
        await check_credit(user_id)
    assert statements.executions == []


async def test_check_credit_commits_the_wallet_it_creates(engine_db: Session) -> None:
    _server(billing={"enabled": True, "default_monthly_credit": 5})
    user_id = add_user(engine_db).id
    engine_db.commit()
    await check_credit(user_id)
    with new_session() as db:
        assert db.scalar(select(Wallet).where(Wallet.user_id == user_id)) is not None
        assert balance(db, user_id) == 5_000_000


def test_no_limit_passes_both_checks_far_below_zero(db: Session) -> None:
    _server(billing={"enabled": True})
    user = add_user(db)
    update_wallet(db, user.id, {"no_limit": True})
    _spend(db, user, 10**12)
    admit(db, user)
    assert overdrawn(db, user.id) is False


def test_overdrawn_only_below_zero_and_with_billing_on(db: Session) -> None:
    user = add_user(db)
    _server(billing={"enabled": True})
    assert overdrawn(db, user.id) is False
    _spend(db, user, 1)
    assert overdrawn(db, user.id) is True
    _server(billing={"enabled": False})
    assert overdrawn(db, user.id) is False


def test_overdrawn_reads_the_balance_after_the_first_top_up(db: Session) -> None:
    user = add_user(db)
    _server(billing={"enabled": False, "default_monthly_credit": 5})
    _spend(db, user, 1)
    _server(billing={"enabled": True, "default_monthly_credit": 5})
    assert overdrawn(db, user.id) is False


def _topup_month(db: Session, user) -> object:
    return db.scalar(select(Wallet.topup_month).where(Wallet.user_id == user.id))


def test_no_limit_gets_no_top_up_until_it_has_a_limit_again(db: Session) -> None:
    user = add_user(db)
    wallet = wallet_for(db, user.id)
    update_wallet(db, user.id, {"monthly_credit": 3_000_000, "no_limit": True})

    assert top_up(db, wallet, JAN) is None
    assert top_up_due(db, JAN) == 0
    assert _topup_month(db, user) is None

    update_wallet(db, user.id, {"no_limit": False})
    assert top_up_due(db, JAN) == 1
    assert balance(db, user.id) == 3_000_000


def test_credit_stays_when_the_limit_is_switched_off_and_on(db: Session) -> None:
    user = add_user(db)
    grant(db, user.id, 2_000_000, actor_id=user.id, note="x")
    update_wallet(db, user.id, {"no_limit": True})
    update_wallet(db, user.id, {"no_limit": False})
    assert balance(db, user.id) == 2_000_000
    assert len(list(db.scalars(select(LedgerEntry)))) == 1


def test_a_cleared_credit_stays_closed_at_zero_after_the_next_month(
    db: Session,
) -> None:
    _server(billing={"enabled": True, "default_monthly_credit": None})
    user = add_user(db)
    update_wallet(db, user.id, {"monthly_credit": 1_000_000})
    top_up_due(db, JAN)
    _spend(db, user, 1_000_000)
    update_wallet(db, user.id, {"monthly_credit": None})

    assert top_up_due(db, FEB) == 0
    with pytest.raises(BudgetExhaustedError):
        admit(db, user)


def test_format_amount_uses_the_billing_currency() -> None:
    settings_override(billing={"currency": "EUR"})
    assert format_amount(-1_234_567) == "-1.23 EUR"
    assert format_amount(0) == "0.00 EUR"
