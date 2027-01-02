"""Assemble the usage API responses from the ledger queries."""

import uuid
from datetime import date, datetime
from itertools import groupby

from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.models import (
    LedgerEntry,
    Meter,
    Project,
    User,
    Wallet,
    utcnow,
)
from pypsa_app.backend.schemas.usage import (
    AdminUsageResponse,
    AdminUserUsage,
    DailyUsage,
    MeterUsage,
    MeUsageResponse,
    MeWalletResponse,
    ProjectUsage,
    ResourceUsage,
)
from pypsa_app.backend.services.access.policy import readable_projects_clause
from pypsa_app.backend.services.metering import prices
from pypsa_app.backend.services.metering.ledger import balance
from pypsa_app.backend.services.metering.queries import (
    DAY,
    balances,
    first_usage_month,
    month_bounds,
    month_usage,
)
from pypsa_app.backend.services.metering.wallets import wallet_for
from pypsa_app.backend.settings import current


def parse_month(value: str | None, now: datetime) -> date:
    """Return the first of the `YYYY-MM` month, the one of `now` when absent."""
    if value is None:
        return date(now.year, now.month, 1)
    year, month = value.split("-")
    return date(int(year), int(month), 1)


def check_month(value: str | None) -> str | None:
    """Reject year 0 of a `YYYY-MM` month, which no date can hold."""
    if value is None:
        return value
    if int(value.split("-")[0]) == 0:
        msg = "month out of range"
        raise ValueError(msg)
    return value


def _label(month: date) -> str:
    return f"{month.year:04d}-{month.month:02d}"


def me_wallet(db: Session, user: User) -> MeWalletResponse:
    """Return the user's wallet, created on first read, when gating is on."""
    settings = current()
    if not settings.billing.enabled:
        return MeWalletResponse(currency=settings.billing.currency, gating=False)
    wallet = wallet_for(db, user.id)
    db.commit()
    return MeWalletResponse(
        currency=settings.billing.currency,
        gating=True,
        balance=balance(db, user.id),
        monthly_credit=wallet.monthly_credit,
        no_limit=wallet.no_limit,
        next_top_up=None
        if wallet.no_limit or wallet.monthly_credit is None
        else month_bounds(parse_month(None, utcnow()))[1].date(),
    )


def _meters(db: Session, user_id: uuid.UUID, month: date) -> list[MeterUsage]:
    by = (LedgerEntry.meter, LedgerEntry.resource, LedgerEntry.unit)
    rows = month_usage(db, month, *by, user_id=user_id)
    meters = []
    for meter, group in groupby(rows, key=lambda r: r.meter):
        if meter is None:
            continue
        parts = list(group)
        units = {r.unit for r in parts}
        meters.append(
            MeterUsage(
                meter=meter,
                unit=units.pop() if len(units) == 1 else None,
                quantity=float(sum(r.quantity for r in parts)),
                amount=sum(r.spend for r in parts),
                resources=[
                    ResourceUsage(
                        resource=r.resource,
                        unit=r.unit,
                        quantity=float(r.quantity),
                        amount=r.spend,
                    )
                    for r in parts
                ],
            )
        )
    return meters


def _projects(db: Session, user: User, month: date) -> list[ProjectUsage]:
    rows = month_usage(db, month, LedgerEntry.project_id, user_id=user.id)
    ids = {r.project_id for r in rows if r.project_id is not None}
    readable = readable_projects_clause(
        user,
        instance_visible_enabled=current().auth.sharing_instance_visible_enabled,
    )
    names = (
        dict(
            db.execute(
                select(Project.id, Project.name).where(Project.id.in_(ids), readable)
            )
            .tuples()
            .all()
        )
        if ids
        else {}
    )
    # Deleted and unreadable projects share one unnamed row.
    amounts: dict[uuid.UUID | None, int] = {}
    for r in rows:
        key = r.project_id if r.project_id in names else None
        amounts[key] = amounts.get(key, 0) + r.spend
    return [
        ProjectUsage(
            project_id=project_id,
            project_name=names.get(project_id) if project_id else None,
            amount=amount,
        )
        for project_id, amount in sorted(
            amounts.items(), key=lambda item: item[1], reverse=True
        )
    ]


def _daily(db: Session, month: date, user_id: uuid.UUID | None) -> list[DailyUsage]:
    rows = month_usage(db, month, DAY, LedgerEntry.meter, user_id=user_id)
    return [
        DailyUsage(day=r.day, meter=r.meter, quantity=float(r.quantity), amount=r.spend)
        for r in rows
    ]


def me_usage(db: Session, user: User, month: date) -> MeUsageResponse:
    """Return the user's spend in one month by meter, resource, project and day."""
    meters = _meters(db, user.id, month)
    first = first_usage_month(db, user_id=user.id)
    return MeUsageResponse(
        month=_label(month),
        currency=current().billing.currency,
        priced=prices.any_priced(),
        total=sum(m.amount for m in meters),
        meters=meters,
        projects=_projects(db, user, month),
        daily=_daily(db, month, user.id),
        first_month=None if first is None else _label(first),
    )


def admin_usage(db: Session, month: date) -> AdminUsageResponse:
    """Instance spend in one month, with a row per user. Creates no wallet."""
    by_user: dict[uuid.UUID, dict[Meter, int]] = {}
    for row in month_usage(db, month, LedgerEntry.user_id, LedgerEntry.meter):
        by_user.setdefault(row.user_id, {})[row.meter] = row.spend
    wallets = {w.user_id: w for w in db.scalars(select(Wallet))}
    held = balances(db)
    unlimited = {user_id for user_id, w in wallets.items() if w.no_limit}
    rows = [
        AdminUserUsage(
            user_id=user_id,
            username=username,
            balance=held.get(user_id, 0),
            monthly_credit=wallet.monthly_credit if wallet else None,
            no_limit=user_id in unlimited,
            by_meter=by_user.get(user_id, {}),
            total=sum(by_user.get(user_id, {}).values()),
        )
        for user_id, username in db.execute(select(User.id, User.username)).tuples()
        for wallet in [wallets.get(user_id)]
    ]
    rows.sort(key=lambda r: (-r.total, r.username))
    first = first_usage_month(db, user_id=None)
    return AdminUsageResponse(
        month=_label(month),
        first_month=None if first is None else _label(first),
        currency=current().billing.currency,
        priced=prices.any_priced(),
        total=sum(r.total for r in rows),
        outstanding_credit=sum(
            b for user_id, b in held.items() if b > 0 and user_id not in unlimited
        ),
        daily=_daily(db, month, None),
        users=rows,
    )
