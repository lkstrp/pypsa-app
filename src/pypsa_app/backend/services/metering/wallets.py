"""Wallets, monthly top-ups and the budget gate over the ledger balance."""

import asyncio
import uuid
from collections.abc import Mapping
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.database import new_session, savepoint
from pypsa_app.backend.errors import BudgetExhaustedError
from pypsa_app.backend.models import (
    LedgerEntry,
    LedgerKind,
    User,
    Wallet,
    utcnow,
)
from pypsa_app.backend.schemas.wallets import WalletResponse
from pypsa_app.backend.services.metering.ledger import balance
from pypsa_app.backend.settings import current

if TYPE_CHECKING:
    from sqlalchemy.engine import CursorResult

_MICRO = 1_000_000


def format_amount(micros: int) -> str:
    """`micros` in the billing currency to two decimals."""
    value = (Decimal(micros) / _MICRO).quantize(Decimal("0.01"), ROUND_HALF_UP)
    return f"{value} {current().billing.currency}"


def _month_start(now: datetime) -> date:
    return date(now.year, now.month, 1)


def wallet_for(db: Session, user_id: uuid.UUID) -> Wallet:
    """Return the user's wallet.

    It is created with the default monthly credit on first need.
    """
    wallet = db.scalar(select(Wallet).where(Wallet.user_id == user_id))
    if wallet is not None:
        return wallet
    default = current().billing.default_monthly_credit
    try:
        with savepoint(db):
            wallet = Wallet(
                user_id=user_id,
                monthly_credit=None if default is None else round(default * _MICRO),
            )
            db.add(wallet)
    except IntegrityError:
        # A concurrent request created it first.
        return db.scalars(select(Wallet).where(Wallet.user_id == user_id)).one()
    top_up(db, wallet, utcnow())
    db.flush()  # sessions do not autoflush, and callers read the balance next
    return wallet


def book_signup_credit(db: Session, user_id: uuid.UUID) -> LedgerEntry | None:
    """Add the one-time credit of an account made in this transaction. No commit.

    None while billing is off or no credit is set.
    """
    billing = current().billing
    if not billing.enabled:
        return None
    amount = round((billing.signup_credit or 0) * _MICRO)
    if amount == 0:
        return None
    entry = LedgerEntry(user_id=user_id, kind=LedgerKind.SIGNUP, amount=amount)
    db.add(entry)
    return entry


def top_up(db: Session, wallet: Wallet, now: datetime) -> LedgerEntry | None:
    """Raise the balance to the monthly credit once per month, never lowering it.

    A wallet with no limit is skipped and keeps its month, so it is behind once
    it has a limit again.
    """
    credit = wallet.monthly_credit
    if credit is None:
        return None
    month = _month_start(now)
    claimed = db.execute(
        update(Wallet)
        .where(
            Wallet.id == wallet.id,
            Wallet.no_limit.is_(False),
            or_(Wallet.topup_month.is_(None), Wallet.topup_month < month),
        )
        .values(topup_month=month)
        .execution_options(synchronize_session=False)
    )
    if cast("CursorResult[Any]", claimed).rowcount != 1:
        return None
    db.expire(wallet, ["topup_month"])
    amount = max(0, credit - balance(db, wallet.user_id))
    if amount == 0:
        return None
    entry = LedgerEntry(user_id=wallet.user_id, kind=LedgerKind.TOPUP, amount=amount)
    db.add(entry)
    return entry


def top_up_due(db: Session, now: datetime) -> int:
    """Top up every wallet whose month is behind, and return the rows written."""
    month = _month_start(now)
    wallets = db.scalars(
        select(Wallet).where(
            Wallet.monthly_credit.is_not(None),
            Wallet.no_limit.is_(False),
            or_(Wallet.topup_month.is_(None), Wallet.topup_month < month),
        )
    ).all()
    written = sum(top_up(db, wallet, now) is not None for wallet in wallets)
    db.commit()
    return written


def grant(
    db: Session, user_id: uuid.UUID, amount: int, *, actor_id: uuid.UUID, note: str
) -> LedgerEntry:
    """Credit `amount` micro-units to the user, committed."""
    if amount <= 0:
        msg = "a grant amount must be positive"
        raise ValueError(msg)
    entry = LedgerEntry(
        user_id=user_id,
        kind=LedgerKind.GRANT,
        amount=amount,
        detail={"by": str(actor_id), "note": note},
    )
    db.add(entry)
    db.commit()
    return entry


def update_wallet(db: Session, user_id: uuid.UUID, fields: Mapping[str, Any]) -> Wallet:
    """Set `monthly_credit` (None clears it) and `no_limit` where given, committed."""
    wallet = wallet_for(db, user_id)
    if "monthly_credit" in fields:
        wallet.monthly_credit = fields["monthly_credit"]
    if "no_limit" in fields:
        wallet.no_limit = fields["no_limit"]
    db.commit()
    return wallet


def wallet_response(db: Session, user_id: uuid.UUID) -> WalletResponse:
    """Return the user's wallet and balance, created on first need and committed."""
    wallet = wallet_for(db, user_id)
    db.commit()
    return WalletResponse(
        user_id=user_id,
        balance=balance(db, user_id),
        monthly_credit=wallet.monthly_credit,
        no_limit=wallet.no_limit,
        currency=current().billing.currency,
    )


def _require_credit(db: Session, user_id: uuid.UUID) -> None:
    """Refuse a wallet with a limit and no credit left."""
    wallet = wallet_for(db, user_id)  # may top up, so read the balance after
    if wallet.no_limit:
        return
    funds = balance(db, user_id)
    if funds > 0:
        return
    msg = f"Your balance is {format_amount(funds)}; ask an admin for credit."
    raise BudgetExhaustedError(msg)


def admit(db: Session, user: User) -> None:
    """Refuse a wallet with a limit and no credit left. A no-op while billing is off."""
    if not current().billing.enabled:
        return
    _require_credit(db, user.id)


async def check_credit(user_id: uuid.UUID) -> None:
    """Refuse as `admit` does, on its own session and off the event loop."""
    if not current().billing.enabled:
        return
    await asyncio.to_thread(_check_credit, user_id)


def _check_credit(user_id: uuid.UUID) -> None:
    with new_session() as db:
        _require_credit(db, user_id)
        db.commit()  # the wallet may be new


def overdrawn(db: Session, user_id: uuid.UUID) -> bool:
    """Whether a wallet with a limit is below zero. False while billing is off."""
    if not current().billing.enabled:
        return False
    wallet = wallet_for(db, user_id)  # may top up, so read the balance after
    return not wallet.no_limit and balance(db, user_id) < 0


def patch_wallet(
    db: Session, user_id: uuid.UUID, fields: Mapping[str, Any]
) -> WalletResponse:
    """Apply the given fields, skipping a null `no_limit`, and return the wallet."""
    fields = dict(fields)
    if fields.get("no_limit") is None:
        fields.pop("no_limit", None)
    update_wallet(db, user_id, fields)
    return wallet_response(db, user_id)


def grant_credit(
    db: Session, user_id: uuid.UUID, amount: int, *, actor_id: uuid.UUID, note: str
) -> WalletResponse:
    """Credit the wallet, created first so its top-up precedes the grant."""
    wallet_response(db, user_id)
    grant(db, user_id, amount, actor_id=actor_id, note=note)
    return wallet_response(db, user_id)
