"""Month, source and balance queries over the ledger.

Spend queries read ``usage`` rows only and return spend as a positive int, the
negated sum of ``amount``, so credits never count.
"""

import uuid
from collections.abc import Collection, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import BigInteger, ColumnElement, Date, Row, cast, func, select
from sqlalchemy.orm import InstrumentedAttribute, Session

from pypsa_app.backend.models import LedgerEntry, LedgerKind, Wallet

_USAGE = LedgerEntry.kind == LedgerKind.USAGE

# The `Date` type makes sqlite return a date, as postgres does.
DAY = func.date(LedgerEntry.created_at, type_=Date).label("day")


def month_bounds(month: date) -> tuple[datetime, datetime]:
    """Naive-UTC ``[first of month, first of next month)``, at most ``datetime.max``."""
    start = datetime(month.year, month.month, 1, tzinfo=UTC)
    if (month.year, month.month) == (date.max.year, date.max.month):
        end = datetime.max  # noqa: DTZ901 naive, as created_at is
    else:
        end = (start + timedelta(days=32)).replace(day=1, tzinfo=None)
    return start.replace(tzinfo=None), end


def _in_month(month: date) -> tuple[ColumnElement[bool], ...]:
    start, end = month_bounds(month)
    return (_USAGE, LedgerEntry.created_at >= start, LedgerEntry.created_at < end)


def _spend(total: int | Decimal | None) -> int:
    return -int(total or 0)


def month_usage(
    db: Session,
    month: date,
    *by: InstrumentedAttribute[Any] | ColumnElement[Any],
    user_id: uuid.UUID | None = None,
) -> Sequence[Row[Any]]:
    """Sparse usage of a month, grouped and ordered by the ``by`` columns.

    A row holds the ``by`` columns, then ``quantity`` and ``spend``.
    """
    query = (
        select(
            *by,
            func.sum(LedgerEntry.quantity).label("quantity"),
            # postgres sums a bigint to a numeric.
            cast(-func.sum(LedgerEntry.amount), BigInteger).label("spend"),
        )
        .where(*_in_month(month))
        .group_by(*by)
        .order_by(*by)
    )
    if user_id is not None:
        query = query.where(LedgerEntry.user_id == user_id)
    return db.execute(query).all()


def _source_costs(
    db: Session, kind: str, ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, int]:
    if not ids:
        return {}
    rows = db.execute(
        select(LedgerEntry.source_id, func.sum(LedgerEntry.amount))
        .where(
            _USAGE,
            LedgerEntry.source_kind == kind,
            LedgerEntry.source_id.in_([str(i) for i in ids]),
        )
        .group_by(LedgerEntry.source_id)
    )
    return {uuid.UUID(source): _spend(total) for source, total in rows}


def message_costs(
    db: Session, message_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, int]:
    """Spend per message, only messages with usage rows get a key."""
    return _source_costs(db, "message", message_ids)


def first_usage_month(db: Session, *, user_id: uuid.UUID | None = None) -> date | None:
    """Return the first of the month holding the earliest usage row."""
    query = select(func.min(LedgerEntry.created_at)).where(_USAGE)
    if user_id is not None:
        query = query.where(LedgerEntry.user_id == user_id)
    first = db.scalar(query)
    return None if first is None else date(first.year, first.month, 1)


def balances(
    db: Session, user_ids: Collection[uuid.UUID] | None = None
) -> dict[uuid.UUID, int]:
    """Return the signed ledger sum per user, all kinds. Never creates a wallet."""
    query = select(LedgerEntry.user_id, func.sum(LedgerEntry.amount)).group_by(
        LedgerEntry.user_id
    )
    if user_ids is not None:
        query = query.where(LedgerEntry.user_id.in_(user_ids))
    return {user: int(total) for user, total in db.execute(query)}


def no_limit_users(db: Session, user_ids: Collection[uuid.UUID]) -> set[uuid.UUID]:
    """Users whose wallet has no limit. Never creates a wallet."""
    query = select(Wallet.user_id).where(
        Wallet.no_limit.is_(True), Wallet.user_id.in_(user_ids)
    )
    return set(db.scalars(query))
