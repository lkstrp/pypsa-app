"""Writing and reading the usage ledger."""

import logging
import uuid
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import BigInteger, Numeric, cast, func, select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.models import (
    AgentMessage,
    LedgerEntry,
    LedgerKind,
    Meter,
    Project,
)
from pypsa_app.backend.settings import current

logger = logging.getLogger(__name__)

# The scales of the `quantity` and `unit_price` columns.
_QUANTITY_SCALE = Decimal("1e-6")
_PRICE_SCALE = Decimal("1e-9")


@dataclass(frozen=True)
class UsageTotal:
    user_id: uuid.UUID
    project_id: uuid.UUID | None
    meter: Meter | None
    resource: str | None
    unit: str | None
    quantity: Decimal
    amount: int


@dataclass(frozen=True)
class Cost:
    """Spend over a set of usage rows, in micro-units of the billing currency."""

    amount: int
    currency: str
    unpriced: list[str]


def _amount(quantity: Decimal, unit_price: Decimal) -> int:
    return -int((quantity * unit_price).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def record_usage(  # noqa: PLR0913
    db: Session,
    *,
    user_id: uuid.UUID,
    project_id: uuid.UUID | None,
    meter: Meter,
    resource: str | None,
    unit: str,
    quantity: Decimal,
    unit_price: Decimal,
    source_kind: str,
    source_id: str,
    detail: dict[str, Any] | None = None,
) -> LedgerEntry | None:
    """Write a usage row, flushed in a savepoint and not committed.

    Zero quantity writes nothing. A row whose project is gone is written without
    one, so the user still pays. A run is refused, `record_sample` writes its use.
    """
    if source_kind == "run":
        msg = "a run's use is written per job, through record_sample"
        raise ValueError(msg)
    quantity = Decimal(quantity)
    if quantity == 0:
        return None
    unit_price = Decimal(unit_price)

    def insert_row(project_id: uuid.UUID | None) -> LedgerEntry:
        entry = LedgerEntry(
            user_id=user_id,
            project_id=project_id,
            kind=LedgerKind.USAGE,
            meter=meter,
            resource=resource,
            unit=unit,
            quantity=quantity,
            unit_price=unit_price,
            amount=_amount(quantity, unit_price),
            source_kind=source_kind,
            source_id=source_id,
            detail=detail,
        )
        db.add(entry)
        return entry

    return _write_for_project(db, project_id, insert_row)


def _write_for_project[T](
    db: Session,
    project_id: uuid.UUID | None,
    write: Callable[[uuid.UUID | None], T],
) -> T:
    """Run `write` in a savepoint, again without the project when that is gone."""
    # The caller's pending rows must not fail inside the savepoint of this one.
    db.flush()
    _begin_sqlite(db)
    try:
        with db.begin_nested():
            return write(project_id)
    except IntegrityError:
        if project_id is None or db.scalar(
            select(Project.id).where(Project.id == project_id)
        ):
            raise
    _begin_sqlite(db)
    with db.begin_nested():
        return write(None)


def _begin_sqlite(db: Session) -> None:
    """Open the transaction a savepoint nests in. A no-op on Postgres.

    pysqlite begins one only before DML, so releasing a first savepoint would commit.
    """
    if db.get_bind().dialect.name != "sqlite":
        return
    connection = db.connection().connection.dbapi_connection
    if connection is not None and not connection.in_transaction:
        connection.execute("BEGIN")


def record_sample(  # noqa: PLR0913
    db: Session,
    *,
    user_id: uuid.UUID,
    project_id: uuid.UUID | None,
    meter: Meter,
    resource: str | None,
    unit: str,
    unit_price: Decimal,
    source_kind: str,
    source_id: str,
    source_part: str,
    quantity: Decimal,
) -> bool:
    """Write the entry of a job, or raise it to a higher total. True when it did.

    The entry keeps the price, the time and the project of its first look. An equal
    total changes nothing, a lower one is logged too. A concurrent writer of the same
    job waits for the first to commit. The caller commits.
    """
    if not source_part:
        msg = "a usage sample needs a source_part, the unique key skips an empty one"
        raise ValueError(msg)
    # Rounded to the column scales first, so that a raise, which reads the stored
    # price, computes with the same numbers as the first look.
    quantity = Decimal(quantity).quantize(_QUANTITY_SCALE, rounding=ROUND_HALF_UP)
    unit_price = Decimal(unit_price).quantize(_PRICE_SCALE, rounding=ROUND_HALF_UP)
    dialect = postgresql if db.get_bind().dialect.name == "postgresql" else sqlite

    def upsert(project_id: uuid.UUID | None) -> uuid.UUID | None:
        statement = dialect.insert(LedgerEntry).values(
            user_id=user_id,
            project_id=project_id,
            kind=LedgerKind.USAGE,
            meter=meter,
            resource=resource,
            unit=unit,
            quantity=quantity,
            unit_price=unit_price,
            amount=_amount(quantity, unit_price),
            source_kind=source_kind,
            source_id=source_id,
            source_part=source_part,
        )
        total = statement.excluded.quantity
        cost = func.round(total * LedgerEntry.unit_price, type_=Numeric)
        return db.scalar(
            statement.on_conflict_do_update(
                index_elements=["source_kind", "source_id", "source_part"],
                set_={"quantity": total, "amount": -cast(cost, BigInteger)},
                where=LedgerEntry.quantity < total,
            ).returning(LedgerEntry.id)
        )

    try:
        if quantity and _write_for_project(db, project_id, upsert) is not None:
            return True
    except IntegrityError:
        logger.warning(
            "a usage sample was refused: source_kind=%s source_id=%s source_part=%s",
            source_kind,
            source_id,
            source_part,
            exc_info=True,
        )
        return False
    recorded = db.scalar(
        select(LedgerEntry.quantity).where(
            LedgerEntry.source_kind == source_kind,
            LedgerEntry.source_id == source_id,
            LedgerEntry.source_part == source_part,
        )
    )
    if recorded is not None and quantity < recorded:
        logger.warning(
            "dropping a usage sample below the recorded sum: "
            "source_kind=%s source_id=%s source_part=%s",
            source_kind,
            source_id,
            source_part,
        )
    return False


def balance(db: Session, user_id: uuid.UUID) -> int:
    total = db.scalar(
        select(func.coalesce(func.sum(LedgerEntry.amount), 0)).where(
            LedgerEntry.user_id == user_id
        )
    )
    return int(total or 0)


def usage(
    db: Session,
    *,
    user_id: uuid.UUID | None = None,
    project_id: uuid.UUID | None = None,
    meter: Meter | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
) -> list[UsageTotal]:
    """Usage totals per user, project, meter, resource, unit in [since, until)."""
    keys = (
        LedgerEntry.user_id,
        LedgerEntry.project_id,
        LedgerEntry.meter,
        LedgerEntry.resource,
        LedgerEntry.unit,
    )
    query = (
        select(*keys, func.sum(LedgerEntry.quantity), func.sum(LedgerEntry.amount))
        .where(LedgerEntry.kind == LedgerKind.USAGE)
        .group_by(*keys)
        .order_by(*keys)
    )
    if user_id is not None:
        query = query.where(LedgerEntry.user_id == user_id)
    if project_id is not None:
        query = query.where(LedgerEntry.project_id == project_id)
    if meter is not None:
        query = query.where(LedgerEntry.meter == meter)
    if since is not None:
        query = query.where(LedgerEntry.created_at >= since)
    if until is not None:
        query = query.where(LedgerEntry.created_at < until)
    return [
        UsageTotal(
            user_id=uid,
            project_id=pid,
            meter=m,
            resource=res,
            unit=u,
            quantity=Decimal(qty),
            amount=int(amt),
        )
        for uid, pid, m, res, u, qty, amt in db.execute(query)
    ]


def _cost(db: Session, *conditions: Any) -> Cost:
    rows = (
        LedgerEntry.kind == LedgerKind.USAGE,
        *conditions,
    )
    total = db.scalar(select(func.sum(LedgerEntry.amount)).where(*rows))
    unpriced = db.scalars(
        select(LedgerEntry.resource)
        .where(
            *rows,
            LedgerEntry.meter.in_((Meter.LLM, Meter.COMPUTE)),
            LedgerEntry.unit_price == 0,
            LedgerEntry.quantity > 0,
            LedgerEntry.resource.is_not(None),
        )
        .distinct()
        .order_by(LedgerEntry.resource)
    ).all()
    return Cost(
        amount=-int(total or 0),
        currency=current().billing.currency,
        unpriced=[r for r in unpriced if r is not None],
    )


def session_cost(db: Session, session_id: uuid.UUID) -> Cost:
    """LLM spend on the session's messages, regenerated versions included."""
    message_ids = [
        str(i)
        for i in db.scalars(
            select(AgentMessage.id).where(AgentMessage.session_id == session_id)
        )
    ]
    return _cost(
        db,
        LedgerEntry.meter == Meter.LLM,
        LedgerEntry.source_kind == "message",
        LedgerEntry.source_id.in_(message_ids),
    )


def _run_costs(db: Session, run_ids: list[str]) -> dict[str, Cost]:
    rows = (
        LedgerEntry.kind == LedgerKind.USAGE,
        LedgerEntry.meter.in_((Meter.COMPUTE, Meter.EXEC)),
        LedgerEntry.source_kind == "run",
        LedgerEntry.source_id.in_(run_ids),
    )
    totals = dict(
        db.execute(
            select(LedgerEntry.source_id, func.sum(LedgerEntry.amount))
            .where(*rows)
            .group_by(LedgerEntry.source_id)
        )
        .tuples()
        .all()
    )
    unpriced: dict[str, list[str]] = {}
    for source_id, resource in db.execute(
        select(LedgerEntry.source_id, LedgerEntry.resource)
        .where(
            *rows,
            LedgerEntry.meter == Meter.COMPUTE,
            LedgerEntry.unit_price == 0,
            LedgerEntry.quantity > 0,
            LedgerEntry.resource.is_not(None),
        )
        .distinct()
        .order_by(LedgerEntry.resource)
    ).tuples():
        if source_id is not None and resource is not None:
            unpriced.setdefault(source_id, []).append(resource)
    currency = current().billing.currency
    return {
        i: Cost(
            amount=-int(totals.get(i) or 0),
            currency=currency,
            unpriced=unpriced.get(i, []),
        )
        for i in run_ids
    }


def run_cost(db: Session, run_id: uuid.UUID | str) -> Cost:
    """Compute and exec spend charged to the run."""
    return _run_costs(db, [str(run_id)])[str(run_id)]


def run_core_seconds(db: Session, run_id: uuid.UUID | str) -> float | None:
    """Core-seconds charged to the run, None when it has no usage rows."""
    total = db.scalar(
        select(func.sum(LedgerEntry.quantity)).where(
            LedgerEntry.kind == LedgerKind.USAGE,
            LedgerEntry.meter.in_((Meter.COMPUTE, Meter.EXEC)),
            LedgerEntry.source_kind == "run",
            LedgerEntry.source_id == str(run_id),
            LedgerEntry.unit == "core_second",
        )
    )
    return None if total is None else float(total)


def run_costs(db: Session, run_ids: Collection[uuid.UUID]) -> dict[uuid.UUID, Cost]:
    """`run_cost` for each run, in two queries whatever the count."""
    costs = _run_costs(db, [str(i) for i in run_ids]) if run_ids else {}
    return {i: costs[str(i)] for i in run_ids}
