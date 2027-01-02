"""The current user's wallet and usage routes."""

# ruff: noqa: DTZ001

from datetime import date, datetime
from decimal import Decimal

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.me import router as me_router
from pypsa_app.backend.models import (
    LedgerEntry,
    LedgerKind,
    Meter,
    Project,
    ProjectRole,
    User,
    Wallet,
    utcnow,
)
from tests.support.access_loss import remove_from_project
from tests.support.settings import settings_override
from tests.support.users import add_member, add_project, add_user, authenticate_as


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((me_router, "/me"),)


def _row(
    db: Session,
    user: User,
    amount: int,
    at: datetime,
    *,
    kind: LedgerKind = LedgerKind.USAGE,
    meter: Meter | None = Meter.LLM,
    resource: str | None = "model-a",
    unit: str | None = "tokens",
    project: Project | None = None,
) -> None:
    db.add(
        LedgerEntry(
            user_id=user.id,
            project_id=project.id if project else None,
            kind=kind,
            meter=meter,
            resource=resource,
            unit=unit,
            amount=amount,
            quantity=Decimal(10),
            created_at=at,
        )
    )
    db.commit()


def test_wallet_is_created_with_balance_and_next_top_up(
    app: FastAPI, db: Session
) -> None:
    settings_override(
        mode="server", billing={"enabled": True, "default_monthly_credit": 5}
    )
    user = add_user(db)
    authenticate_as(app, user)

    body = TestClient(app).get("/me/wallet").json()

    now = utcnow()
    first_next = date(now.year + now.month // 12, now.month % 12 + 1, 1)
    assert body["gating"] is True
    assert body["balance"] == 5_000_000
    assert body["monthly_credit"] == 5_000_000
    assert body["no_limit"] is False
    assert body["next_top_up"] == first_next.isoformat()
    assert db.query(Wallet).filter_by(user_id=user.id).count() == 1


def test_a_wallet_with_no_limit_has_no_next_top_up(app: FastAPI, db: Session) -> None:
    settings_override(mode="server", billing={"enabled": True})
    user = add_user(db)
    db.add(Wallet(user_id=user.id, monthly_credit=5_000_000, no_limit=True))
    db.commit()
    authenticate_as(app, user)

    body = TestClient(app).get("/me/wallet").json()

    assert body["no_limit"] is True
    assert body["next_top_up"] is None
    assert body["balance"] == 0


def test_wallet_with_gating_off_is_currency_only(app: FastAPI, db: Session) -> None:
    settings_override(mode="server", billing={"enabled": False})
    user = add_user(db)
    authenticate_as(app, user)

    body = TestClient(app).get("/me/wallet").json()

    assert body["gating"] is False
    assert body["balance"] is None
    assert body["monthly_credit"] is None
    assert body["no_limit"] is None
    assert body["next_top_up"] is None
    assert db.query(Wallet).count() == 0


def test_usage_for_a_member(app: FastAPI, db: Session) -> None:
    settings_override(
        mode="server", billing={"llm_prices": {"model-a": {"input": 1, "output": 1}}}
    )
    user = add_user(db)
    project = add_project(db, user, name="Grid")
    _row(db, user, -300, datetime(2026, 3, 5, 10), project=project)
    _row(db, user, -200, datetime(2026, 3, 6, 10), resource="model-b", project=project)
    _row(db, user, -50, datetime(2026, 3, 6, 11), meter=Meter.EXEC, resource="local")
    _row(db, user, -999, datetime(2026, 2, 6, 11))
    _row(db, user, 1_000, datetime(2026, 3, 5, 10), kind=LedgerKind.GRANT, meter=None)
    authenticate_as(app, user)

    body = TestClient(app).get("/me/usage?month=2026-03").json()

    assert body["month"] == "2026-03"
    assert body["priced"] is True
    assert body["total"] == 550
    by_meter = {m["meter"]: m for m in body["meters"]}
    assert by_meter["llm"]["amount"] == 500
    assert by_meter["llm"]["unit"] == "tokens"
    assert {r["resource"]: r["amount"] for r in by_meter["llm"]["resources"]} == {
        "model-a": 300,
        "model-b": 200,
    }
    assert {p["project_name"]: p["amount"] for p in body["projects"]} == {
        "Grid": 500,
        None: 50,
    }
    assert sum(d["amount"] for d in body["daily"]) == 550
    assert body["first_month"] == "2026-02"


def test_usage_refuses_a_month_outside_the_calendar(app: FastAPI, db: Session) -> None:
    settings_override(mode="server")
    authenticate_as(app, add_user(db))
    client = TestClient(app, raise_server_exceptions=False)
    expected = {
        "2026-13": 422,
        "0000-01": 422,
        "\u0660\u0660\u0660\u0660-01": 422,
        "\uff19\uff19\uff19\uff19-12": 422,
        "0001-01": 200,
        "9999-01": 200,
        "9999-11": 200,
        "9999-12": 200,
    }

    codes = {
        month: client.get("/me/usage", params={"month": month}).status_code
        for month in expected
    }

    assert codes == expected


def test_usage_of_a_deleted_project_stays_in_the_totals(
    app: FastAPI, db: Session
) -> None:
    settings_override(mode="server")
    user = add_user(db)
    project = Project(name="Gone")
    db.add(project)
    db.commit()
    project_id = str(project.id)
    _row(db, user, -300, datetime(2026, 3, 5, 10), project=project)
    db.delete(project)
    db.commit()
    authenticate_as(app, user)

    body = TestClient(app).get("/me/usage?month=2026-03").json()

    assert body["total"] == 300
    assert [m["amount"] for m in body["meters"]] == [300]
    assert [d["amount"] for d in body["daily"]] == [300]
    assert project_id not in {p["project_id"] for p in body["projects"]}
    assert "Gone" not in {p["project_name"] for p in body["projects"]}


def test_usage_hides_projects_the_user_can_no_longer_read(
    app: FastAPI, db: Session
) -> None:
    settings_override(mode="server")
    user = add_user(db)
    owner = add_user(db)
    kept = add_project(db, user, name="Kept")
    lost = [add_project(db, owner, name=name) for name in ("Lost", "Also lost")]
    for project in lost:
        add_member(db, project, user, ProjectRole.EDITOR)
    _row(db, user, -100, datetime(2026, 3, 5, 10), project=kept)
    _row(db, user, -300, datetime(2026, 3, 5, 10), project=lost[0])
    _row(db, user, -200, datetime(2026, 3, 6, 10), project=lost[1])
    _row(db, user, -50, datetime(2026, 3, 6, 11))
    for project in lost:
        remove_from_project(db, project, user)
    authenticate_as(app, user)

    body = TestClient(app).get("/me/usage?month=2026-03").json()

    assert body["total"] == 650
    assert body["projects"] == [
        {"project_id": None, "project_name": None, "amount": 550},
        {"project_id": str(kept.id), "project_name": "Kept", "amount": 100},
    ]


def test_usage_of_a_future_month_is_empty(app: FastAPI, db: Session) -> None:
    settings_override(mode="server")
    authenticate_as(app, add_user(db))

    body = TestClient(app).get("/me/usage?month=2099-01").json()

    assert body["total"] == 0
    assert body["meters"] == []
    assert body["first_month"] is None
