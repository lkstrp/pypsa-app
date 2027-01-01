"""Admin user management through HTTP, on top of the refusal tests.

test_admin_authorization.py pins down what unauthorized callers get; this file
covers what an admin can actually do, and the self-protection rules that keep
an admin from locking themselves out.
"""

import contextlib
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal
from typing import Annotated

import pytest
import redis
from fastapi import APIRouter, FastAPI, Header
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.routes.admin import router as admin_router
from pypsa_app.backend.api.routes.auth import router as auth_router
from pypsa_app.backend.database import new_session, session_factory
from pypsa_app.backend.models import (
    LedgerEntry,
    LedgerKind,
    Meter,
    Project,
    User,
    UserRole,
    UserStatus,
    Wallet,
)
from pypsa_app.backend.settings import current
from tests.support.settings import settings_override
from tests.support.users import (
    GOOD_PASSWORD,
    add_admin,
    add_project,
    add_user,
    admin_user,
    authenticate_as,
)


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((admin_router, "/admin"),)


@pytest.fixture
def auth_app(app: FastAPI) -> FastAPI:
    """Admin router plus the real auth router, so password changes can be
    proven by an actual login rather than by peeking at the stored hash.
    """
    app.include_router(auth_router, prefix="/auth")
    return app


def test_list_users_shape(app: FastAPI, db: Session) -> None:
    target = add_user(db)

    res = TestClient(app).get("/admin/users")

    assert res.status_code == 200
    body = res.json()
    assert {u["username"] for u in body["data"]} == {"system", target.username}
    assert body["meta"]["total"] == 2


def test_list_users_filters_by_role(app: FastAPI, db: Session) -> None:
    add_user(db, role=UserRole.ADMIN)

    res = TestClient(app).get(
        "/admin/users",
        params={"filter_q": '{"type": "in", "field": "role", "values": ["admin"]}'},
    )

    assert res.status_code == 200
    assert {u["role"] for u in res.json()["data"]} == {"admin"}


def test_get_user_detail(app: FastAPI, db: Session) -> None:
    target = add_user(db)

    res = TestClient(app).get(f"/admin/users/{target.id}")

    assert res.status_code == 200
    body = res.json()
    assert body["id"] == str(target.id)
    assert body["username"] == target.username


def test_admin_promotes_a_user_and_never_demotes_themselves(
    app: FastAPI, db: Session
) -> None:
    me, target = admin_user(db), add_user(db, password=GOOD_PASSWORD)
    client = TestClient(app)

    res = client.patch(f"/admin/users/{target.id}/role", json={"role": "admin"})

    assert res.status_code == 200
    assert res.json()["role"] == "admin"
    db.refresh(target)
    assert target.role == UserRole.ADMIN

    res = client.patch(f"/admin/users/{me.id}/role", json={"role": "member"})

    assert res.status_code == 422
    db.refresh(me)
    assert me.role == UserRole.ADMIN


def test_admin_approves_a_pending_user_once(app: FastAPI, db: Session) -> None:
    target = add_user(db, status=UserStatus.PENDING)
    client = TestClient(app)

    res = client.post(f"/admin/users/{target.id}/approve")

    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "active"
    assert body["role"] == "member"
    assert client.post(f"/admin/users/{target.id}/approve").status_code == 422


def test_admin_deletes_a_user(app: FastAPI, db: Session) -> None:
    target = add_user(db)
    target_id = target.id
    client = TestClient(app)

    res = client.delete(f"/admin/users/{target_id}")

    assert res.status_code == 200
    assert res.json()["message"] == f"User {target.username} deleted successfully"
    with new_session() as session:
        assert session.get(User, target_id) is None
    assert client.get(f"/admin/users/{target_id}").status_code == 404


def test_admin_user_routes_refuse_an_invalid_body(app: FastAPI, db: Session) -> None:
    """Status is no role, a password needs 15 characters, money has a cap."""
    client = TestClient(app, raise_server_exceptions=False)
    me = f"/admin/users/{admin_user(db).id}"
    good = {"username": "human", "role": "member", "password": GOOD_PASSWORD}
    over_the_cap = (10**15 + 1, 2**63)
    requests = [
        *(
            ("POST", "/admin/users", {**good, **wrong})
            for wrong in (
                {"role": "bot"},
                {"role": "pending"},
                {"password": None},
                {"password": "x" * 14},
                {"username": "   "},
                {"username": "a@b"},
                {"username": "a b"},
                {"username": "J\u00f6rg"},
                {"username": "\u0430lice"},
                {"username": "al\u200bice"},
                {"username": "al/ice"},
                {"username": "al:ice"},
                {"username": "x" * 65},
            )
        ),
        ("POST", f"{me}/reset-password", {"password": "x" * 14}),
        *(
            ("POST", f"{me}/wallet/grants", {"amount": amount})
            for amount in (0, *over_the_cap)
        ),
        *(
            ("PATCH", f"{me}/wallet", {"monthly_credit": credit})
            for credit in over_the_cap
        ),
    ]

    accepted = [
        (path, body)
        for method, path, body in requests
        if client.request(method, path, json=body).status_code != 422
    ]

    assert accepted == []


def test_admin_sets_any_password_of_15_characters(app: FastAPI, db: Session) -> None:
    client = TestClient(app)
    password = "x" * 15

    created = client.post(
        "/admin/users",
        json={"username": "human", "role": "member", "password": password},
    )
    reset = client.post(
        f"/admin/users/{add_user(db).id}/reset-password", json={"password": password}
    )

    assert created.status_code == 201
    assert reset.status_code == 204


def test_admin_create_lowercases_the_email_and_needs_no_verification(
    app: FastAPI,
) -> None:
    res = TestClient(app).post(
        "/admin/users",
        json={"username": "human", "email": "Human@X.org", "password": GOOD_PASSWORD},
    )

    assert res.status_code == 201
    body = res.json()
    assert body["email"] == "human@x.org"
    assert body["status"] == "active"
    assert body["role"] == "member"


def test_create_admin_user(app: FastAPI) -> None:
    res = TestClient(app).post(
        "/admin/users",
        json={"username": "boss", "role": "admin", "password": GOOD_PASSWORD},
    )

    assert res.status_code == 201
    assert res.json()["role"] == "admin"


@pytest.mark.parametrize(
    ("typed", "stored"),
    [("x" * 64, "x" * 64), ("Ada.L_o-9", "Ada.L_o-9"), ("  ada  ", "ada")],
    ids=["64-characters", "punctuation", "padded"],
)
def test_create_user_accepts_a_name_within_the_rule(
    app: FastAPI, typed: str, stored: str
) -> None:
    res = TestClient(app).post(
        "/admin/users",
        json={"username": typed, "role": "member", "password": GOOD_PASSWORD},
    )

    assert res.status_code == 201, res.text
    assert res.json()["username"] == stored


# --- password + activation flows, proven through a real login ---------------


def _create(client: TestClient, username: str, **extra: object) -> str:
    body = {
        "username": username,
        "email": f"{username}@example.com",
        "role": "member",
        "password": GOOD_PASSWORD,
    }
    body.update(extra)
    res = client.post("/admin/users", json=body)
    assert res.status_code == 201, res.text
    return res.json()["id"]


class TestLoginFlows:
    """Server mode, so the auth router's login is real."""

    @pytest.fixture
    def settings_overrides(self) -> dict[str, object]:
        return {"mode": "server", "app": {"base_url": "http://localhost"}}

    def test_created_user_can_log_in(self, auth_app: FastAPI) -> None:
        client = TestClient(auth_app)
        _create(client, "alice")

        by_name = client.post(
            "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
        )
        by_email = client.post(
            "/auth/login",
            json={"identifier": "alice@example.com", "password": GOOD_PASSWORD},
        )

        assert by_name.status_code == 200
        assert by_email.status_code == 200

    def test_reset_password_changes_the_login(self, auth_app: FastAPI) -> None:
        client = TestClient(auth_app)
        user_id = _create(client, "alice")
        new_password = "brand-new-secret"

        reset = client.post(
            f"/admin/users/{user_id}/reset-password", json={"password": new_password}
        )
        assert reset.status_code == 204

        old = client.post(
            "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
        )
        new = client.post(
            "/auth/login", json={"identifier": "alice", "password": new_password}
        )

        assert old.status_code == 401
        assert new.status_code == 200

    def test_only_the_password_decides_who_stays_signed_in(
        self, app: FastAPI, db: Session, redis_client: redis.Redis, redis_url: str
    ) -> None:
        """A password change, a cache clear and a reset, each over real cookies."""
        settings_override(infra={"redis_url": redis_url})
        app.dependency_overrides.clear()
        app.include_router(auth_router, prefix="/api/v1/auth")
        add_admin(db, "root")
        add_user(db, username="alice", password=GOOD_PASSWORD)
        a, b, stolen, admin = (TestClient(app) for _ in range(4))

        def _login(client: TestClient, name: str) -> None:
            body = {"identifier": name, "password": GOOD_PASSWORD}
            assert client.post("/api/v1/auth/login", json=body).status_code == 200

        def _me(client: TestClient) -> int:
            return client.get("/api/v1/auth/me").status_code

        for client, name in ((a, "alice"), (b, "alice"), (admin, "root")):
            _login(client, name)
        stolen.cookies.update(a.cookies)
        assert [_me(c) for c in (a, b, stolen)] == [200, 200, 200]

        changed = a.put(
            "/api/v1/auth/password",
            json={"current_password": GOOD_PASSWORD, "new_password": "brand-new-one-1"},
        )
        assert changed.status_code == 204
        assert [_me(c) for c in (a, b, stolen)] == [200, 401, 401]

        redis_client.set("cached", "1")
        assert admin.delete("/admin/cache/redis").json()["deleted_keys"] == 1
        assert [_me(c) for c in (a, admin)] == [200, 200]

        alice = a.get("/api/v1/auth/me").json()["id"]
        reset = admin.post(
            f"/admin/users/{alice}/reset-password", json={"password": GOOD_PASSWORD}
        )
        assert reset.status_code == 204
        assert [_me(c) for c in (a, admin)] == [401, 200]

    def test_a_disabled_user_cannot_sign_in_until_enabled(
        self, auth_app: FastAPI
    ) -> None:
        client = TestClient(auth_app)
        user = f"/admin/users/{_create(client, 'alice')}"
        login = {"identifier": "alice", "password": GOOD_PASSWORD}

        disable = client.post(f"{user}/disable")
        assert disable.status_code == 200
        assert disable.json()["status"] == "disabled"
        assert client.get(user).json()["status"] == "disabled"
        blocked = client.post("/auth/login", json=login)
        assert blocked.status_code == 403
        assert blocked.json()["code"] == "account_disabled"

        enable = client.post(f"{user}/enable")
        assert enable.status_code == 200
        assert enable.json()["status"] == "active"
        assert client.post("/auth/login", json=login).status_code == 200


# --- last-admin protection --------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "body", "sentence"),
    [
        ("PATCH", "/role", {"role": "member"}, "Cannot demote the last admin"),
        ("POST", "/disable", None, "Cannot disable the last admin"),
        ("DELETE", "", None, "Cannot delete the last admin"),
    ],
    ids=["demote", "disable", "delete"],
)
def test_two_admins_removing_each_other_at_once_keep_one(
    app: FastAPI,
    db: Session,
    method: str,
    path: str,
    body: dict[str, str] | None,
    sentence: str,
) -> None:
    if db.get_bind().dialect.name != "postgresql":
        pytest.skip("row locks need postgres")
    admin_user(db).status = UserStatus.DISABLED
    db.commit()
    first, second = add_admin(db, "first").id, add_admin(db, "second").id

    async def user_from_header(
        x_test_user: Annotated[uuid.UUID, Header()],
    ) -> User | None:
        with new_session() as session:
            return session.get(User, x_test_user)

    app.dependency_overrides[get_current_user_optional] = user_from_header

    # Holds each write until both are past the last-admin check, and times out when a
    # lock keeps the other request from getting that far.
    both_writing = threading.Barrier(2, timeout=2)

    def wait_for_the_other_write(session: Session, *_: object) -> None:
        if any(isinstance(o, User) for o in session.dirty | session.deleted):
            with contextlib.suppress(threading.BrokenBarrierError):
                both_writing.wait()

    event.listen(session_factory.current(), "before_flush", wait_for_the_other_write)

    def remove(pair: tuple[uuid.UUID, uuid.UUID]) -> Response:
        actor, target = pair
        return TestClient(app).request(
            method,
            f"/admin/users/{target}{path}",
            json=body,
            headers={"X-Test-User": str(actor)},
        )

    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(remove, [(first, second), (second, first)]))

    db.expire_all()
    left = db.scalars(
        select(User.id).where(
            User.role == UserRole.ADMIN, User.status == UserStatus.ACTIVE
        )
    ).all()
    assert len(left) == 1
    [refused] = [r for r in responses if r.status_code != 200]
    # 401 or 403 when the winner committed before the loser's access check.
    assert refused.status_code in {401, 403, 409}
    if refused.status_code == 409:
        assert refused.json()["detail"] == sentence


def test_reading_a_wallet_creates_it_with_the_default_credit(
    app: FastAPI, db: Session
) -> None:
    settings_override(mode="server", billing={"default_monthly_credit": 5})
    target = add_user(db)

    res = TestClient(app).get(f"/admin/users/{target.id}/wallet")

    assert res.status_code == 200
    assert res.json() == {
        "user_id": str(target.id),
        "balance": 5_000_000,
        "monthly_credit": 5_000_000,
        "no_limit": False,
        "currency": current().billing.currency,
    }


def test_a_new_account_holds_its_credit_and_is_deletable_until_used(
    app: FastAPI, db: Session
) -> None:
    settings_override(
        mode="server",
        billing={"enabled": True, "signup_credit": 10, "default_monthly_credit": 5},
    )
    client = TestClient(app)
    unused, used = (
        client.post(
            "/admin/users", json={"username": name, "password": GOOD_PASSWORD}
        ).json()["id"]
        for name in ("unused", "used")
    )
    db.add(LedgerEntry(user_id=uuid.UUID(used), kind=LedgerKind.USAGE, amount=-1))
    db.commit()

    wallet = client.get(f"/admin/users/{unused}/wallet")

    assert wallet.json()["balance"] == 10_000_000
    assert client.delete(f"/admin/users/{unused}").status_code == 200
    assert client.get(f"/admin/users/{unused}").status_code == 404
    refused = client.delete(f"/admin/users/{used}")
    assert refused.status_code == 409
    assert refused.json()["detail"] == "User has usage history and cannot be deleted"


def test_patching_a_wallet_sets_and_clears_credit_and_switch_independently(
    app: FastAPI, db: Session
) -> None:
    settings_override(mode="server", billing={"default_monthly_credit": None})
    target = add_user(db)
    client = TestClient(app)
    url = f"/admin/users/{target.id}/wallet"

    def patch(body: dict) -> tuple[int | None, bool]:
        res = client.patch(url, json=body)
        assert res.status_code == 200, res.text
        return res.json()["monthly_credit"], res.json()["no_limit"]

    assert patch({"monthly_credit": 2_000_000}) == (2_000_000, False)
    assert patch({"no_limit": True}) == (2_000_000, True)
    assert patch({"monthly_credit": None}) == (None, True)
    assert patch({"monthly_credit": 3_000_000}) == (3_000_000, True)
    assert patch({"no_limit": False}) == (3_000_000, False)
    assert patch({"no_limit": None}) == (3_000_000, False)


@pytest.mark.parametrize(
    ("method", "suffix", "body"),
    [
        ("GET", "", None),
        ("PATCH", "", {"no_limit": True}),
        ("POST", "/grants", {"amount": 1}),
    ],
    ids=["get", "patch", "grant"],
)
def test_a_member_cannot_touch_a_wallet(
    app: FastAPI, db: Session, method: str, suffix: str, body: dict | None
) -> None:
    settings_override(mode="server")
    member = add_user(db)
    authenticate_as(app, member)

    res = TestClient(app).request(
        method, f"/admin/users/{member.id}/wallet{suffix}", json=body
    )

    assert res.status_code == 403, res.text
    assert db.query(Wallet).count() == 0
    assert db.query(LedgerEntry).count() == 0


def test_a_grant_raises_the_balance(app: FastAPI, db: Session) -> None:
    settings_override(mode="server", billing={"default_monthly_credit": None})
    target = add_user(db)

    res = TestClient(app).post(
        f"/admin/users/{target.id}/wallet/grants",
        json={"amount": 3_000_000, "note": "welcome"},
    )

    assert res.status_code == 200
    assert res.json()["balance"] == 3_000_000


def test_two_grants_at_the_cap_sum_without_overflow(app: FastAPI, db: Session) -> None:
    settings_override(mode="server", billing={"default_monthly_credit": None})
    target = add_user(db)
    client = TestClient(app, raise_server_exceptions=False)
    url = f"/admin/users/{target.id}/wallet/grants"

    first = client.post(url, json={"amount": 10**15})
    second = client.post(url, json={"amount": 10**15})

    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json()["balance"] == 2 * 10**15


def _named(db: Session, username: str, **kwargs: UserRole) -> User:
    user = add_user(db, **kwargs)
    user.username = username
    db.commit()
    return user


def _ledger(
    db: Session,
    user: User,
    amount: int,
    *,
    kind: LedgerKind = LedgerKind.USAGE,
    meter: Meter | None = Meter.LLM,
    at: datetime | None = None,
    project: Project | None = None,
) -> None:
    db.add(
        LedgerEntry(
            user_id=user.id,
            project_id=project.id if project else None,
            kind=kind,
            meter=meter,
            resource="model-a",
            unit="tokens",
            amount=amount,
            quantity=Decimal(10),
            created_at=at or datetime(2026, 3, 5, 10),  # noqa: DTZ001
        )
    )
    db.commit()


def test_admin_usage_totals_daily_and_per_user_rows(app: FastAPI, db: Session) -> None:
    settings_override(
        mode="server", billing={"llm_prices": {"model-a": {"input": 1, "output": 1}}}
    )
    big = _named(db, "big")
    small = _named(db, "small")
    _named(db, "idle")
    db.add(Wallet(user_id=big.id, monthly_credit=7, no_limit=True))
    db.commit()
    _ledger(db, big, 950, kind=LedgerKind.GRANT, meter=None)
    _ledger(db, big, 50, kind=LedgerKind.TOPUP, meter=None)
    _ledger(db, big, -300)
    _ledger(db, big, -100, meter=Meter.EXEC)
    _ledger(db, small, -50)
    _ledger(db, small, -999, at=datetime(2026, 2, 5, 10))  # noqa: DTZ001

    body = TestClient(app).get("/admin/usage?month=2026-03").json()

    assert body["month"] == "2026-03"
    assert body["first_month"] == "2026-02"
    assert body["priced"] is True
    assert body["total"] == 450
    assert body["outstanding_credit"] == 0
    assert sum(d["amount"] for d in body["daily"]) == 450
    rows = {u["username"]: u for u in body["users"]}
    assert [u["username"] for u in body["users"][:3]] == ["big", "small", "idle"]
    assert rows["big"]["total"] == 400
    assert rows["big"]["by_meter"] == {"llm": 300, "exec": 100}
    assert rows["big"]["balance"] == 600
    assert rows["big"]["monthly_credit"] == 7
    assert rows["big"]["no_limit"] is True
    assert rows["idle"]["balance"] == 0
    assert rows["idle"]["monthly_credit"] is None
    assert rows["idle"]["no_limit"] is False
    assert rows["idle"]["by_meter"] == {}


def test_outstanding_credit_leaves_out_wallets_with_no_limit(
    app: FastAPI, db: Session
) -> None:
    settings_override(mode="server")
    unlimited = _named(db, "unlimited")
    limited = _named(db, "limited")
    walletless = _named(db, "walletless")
    overdrawn = _named(db, "overdrawn")
    db.add(Wallet(user_id=unlimited.id, no_limit=True))
    db.add(Wallet(user_id=limited.id, no_limit=False))
    db.commit()
    for user, amount in (
        (unlimited, 1000),
        (limited, 300),
        (walletless, 20),
        (overdrawn, -5),
    ):
        _ledger(db, user, amount, kind=LedgerKind.GRANT, meter=None)

    body = TestClient(app).get("/admin/usage?month=2026-03").json()

    assert body["outstanding_credit"] == 320


@pytest.mark.parametrize(
    ("month", "status"),
    [
        ("0001-01", 200),
        ("9999-12", 200),
        ("0000-01", 422),
        ("2026-13", 422),
        ("\uff19\uff19\uff19\uff19-12", 422),
    ],
    ids=["first", "last", "year-zero", "month-13", "full-width"],
)
def test_admin_usage_answers_at_the_edges_of_the_calendar(
    app: FastAPI, db: Session, month: str, status: int
) -> None:
    settings_override(mode="server")
    authenticate_as(app, admin_user(db))
    client = TestClient(app, raise_server_exceptions=False)

    response = client.get("/admin/usage", params={"month": month})

    assert response.status_code == status


def test_admin_usage_totals_the_usage_of_a_deleted_project(
    app: FastAPI, db: Session
) -> None:
    settings_override(mode="server")
    admin = admin_user(db)
    project = add_project(db, admin)
    _ledger(db, admin, -300, project=project)
    db.delete(project)
    db.commit()
    authenticate_as(app, admin)

    body = TestClient(app).get("/admin/usage?month=2026-03").json()

    assert body["total"] == 300


def test_users_list_carries_balances_when_gating_is_on(
    app: FastAPI, db: Session
) -> None:
    settings_override(mode="server", billing={"enabled": True})
    target = _named(db, "funded")
    _ledger(db, target, 900, kind=LedgerKind.GRANT, meter=None)
    _ledger(db, target, -400)

    data = TestClient(app).get("/admin/users").json()["data"]

    assert {u["username"]: u["balance"] for u in data}["funded"] == 500
    assert all(u["balance"] is not None for u in data)


def test_users_list_carries_no_limit_when_gating_is_on(
    app: FastAPI, db: Session
) -> None:
    settings_override(mode="server", billing={"enabled": True})
    unlimited = _named(db, "unlimited")
    limited = _named(db, "limited")
    _named(db, "walletless")
    db.add(Wallet(user_id=unlimited.id, no_limit=True))
    db.add(Wallet(user_id=limited.id, no_limit=False))
    db.commit()

    data = TestClient(app).get("/admin/users").json()["data"]

    flags = {u["username"]: u["no_limit"] for u in data}
    assert flags["unlimited"] is True
    assert flags["limited"] is False
    assert flags["walletless"] is False
    assert db.query(Wallet).count() == 2


def test_users_list_balance_is_null_when_gating_is_off(
    app: FastAPI, db: Session
) -> None:
    settings_override(mode="server", billing={"enabled": False})
    add_user(db)

    data = TestClient(app).get("/admin/users").json()["data"]

    assert all(u["balance"] is None for u in data)
