"""Tests for per-route rate limiting."""

import logging
import re
import uuid
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.testclient import TestClient
from limits.aio.storage import MemoryStorage
from limits.errors import StorageError

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend import boot
from pypsa_app.backend import cache as cache_module
from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.error_handlers import install_exception_handlers
from pypsa_app.backend.api.ratelimit import (
    build_rate_limiter,
    get_client_ip,
    rate_limit_default,
    rate_limit_expensive,
    rate_limit_key,
    rate_limit_login,
)
from pypsa_app.backend.api.routes.charts import router as charts_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.main import create_app
from pypsa_app.backend.services.assistant.session_log import MemorySessionLog
from pypsa_app.backend.settings import API_V1_PREFIX, Settings
from tests.support.live_run import live_run
from tests.support.schema import install_schema
from tests.support.settings import (
    BUCKET_ENV,
    BUCKET_SETTINGS,
    merged,
    settings_override,
)
from tests.support.statements import captured_statements
from tests.support.worker import IdleWorker

_SERVER_ENV = {
    "PYPSA_APP_MODE": "server",
    **BUCKET_ENV,
    "PYPSA_APP_INFRA_REDIS_URL": "redis://localhost:6379/0",
    "PYPSA_APP_INFRA_DATABASE_URL": "postgresql://x/y",
    "AUTH_ENABLED": "true",
}


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        (_SERVER_ENV, True),
        ({**_SERVER_ENV, "PYPSA_APP_INFRA_RATELIMIT_ENABLED": "false"}, False),
    ],
    ids=["default-on", "override"],
)
def test_ratelimit_enabled(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str], *, expected: bool
) -> None:
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    assert Settings().infra.ratelimit_enabled is expected


def _fake_request(
    *,
    client_host: str | None = "127.0.0.1",
    cf_ip: str | None = None,
    user: object | None = None,
) -> Request:
    """Build a minimal Request stand-in for get_client_ip / rate_limit_key."""
    headers = {"cf-connecting-ip": cf_ip} if cf_ip else {}
    state = SimpleNamespace(user=user)
    client = SimpleNamespace(host=client_host) if client_host else None
    # Cast to Request for the typechecker; the functions only touch the
    # attributes set here.
    return SimpleNamespace(headers=headers, state=state, client=client)


@pytest.mark.parametrize(
    ("trust_cf", "cf_ip", "client_host", "expected"),
    [
        (True, "1.2.3.4", "10.0.0.1", "1.2.3.4"),
        (True, None, "10.0.0.1", "10.0.0.1"),
        (False, "1.2.3.4", "10.0.0.1", "10.0.0.1"),
        (False, None, None, "unknown"),
    ],
    ids=["cf-trusted", "cf-trusted-missing", "cf-untrusted", "no-client"],
)
def test_get_client_ip(
    cf_ip: str | None,
    client_host: str | None,
    expected: str,
    *,
    trust_cf: bool,
) -> None:
    settings_override(mode="server", infra={"trust_cloudflare_ip": trust_cf})
    req = _fake_request(client_host=client_host, cf_ip=cf_ip)
    assert get_client_ip(req) == expected


_ALICE = SimpleNamespace(id="user-uuid", username="alice")


@pytest.mark.parametrize(
    ("user", "run_id", "cf_ip", "client_host", "trust_cf", "expected"),
    [
        (_ALICE, None, None, "10.0.0.1", False, "user:user-uuid"),
        (_ALICE, "run-1", None, "10.0.0.1", False, "user:user-uuid"),
        (None, "run-1", None, "10.0.0.9", False, "run:run-1"),
        (None, None, None, "10.0.0.9", False, "ip:10.0.0.9"),
        (None, None, "1.2.3.4", "10.0.0.9", True, "ip:1.2.3.4"),
        (None, None, "1.2.3.4", "10.0.0.9", False, "ip:10.0.0.9"),
        (None, None, None, "2001:db8::1", False, "ip:2001:db8::/64"),
        (None, None, "2001:db8:0:1::9", "10.0.0.9", True, "ip:2001:db8:0:1::/64"),
        (None, None, None, "::ffff:1.2.3.4", False, "ip:1.2.3.4"),
        (None, None, None, "::ffff:1.2.3.5", False, "ip:1.2.3.5"),
        (None, None, None, "fe80::1%eth0", False, "ip:fe80::/64"),
        (None, None, None, "testclient", False, "ip:testclient"),
        (None, None, None, None, False, "ip:unknown"),
    ],
    ids=[
        "user",
        "user-with-run",
        "run",
        "anon",
        "anon-trusted-cf",
        "anon-forged-cf",
        "ipv6",
        "ipv6-trusted-cf",
        "ipv4-mapped",
        "ipv4-mapped-other",
        "ipv6-zone",
        "no-address",
        "no-client",
    ],
)
def test_rate_limit_key(
    user: object | None,
    run_id: str | None,
    cf_ip: str | None,
    client_host: str | None,
    expected: str,
    *,
    trust_cf: bool,
) -> None:
    settings_override(mode="server", infra={"trust_cloudflare_ip": trust_cf})
    req = _fake_request(user=user, client_host=client_host, cf_ip=cf_ip)
    assert rate_limit_key(req, user, run_id) == expected


# --- limits-based dependency functions over the HTTP boundary ---


_DETAIL_RE = re.compile(r"Too many requests\. Try again in \d+ seconds\.")


def _limits_settings(**overrides: object) -> Settings:
    return Settings(
        **merged(
            {
                "mode": "server",
                "infra": {
                    "database_url": "postgresql://x/y",
                    "redis_url": "redis://localhost:6379/0",
                },
            },
            BUCKET_SETTINGS,
            overrides,
        )
    )


class _Identity:
    """Mutable holder so a test can switch the requesting user mid-client."""

    def __init__(self) -> None:
        self.user: object | None = None


def _limits_app(
    settings: Settings,
    identity: _Identity,
    storage: MemoryStorage | None = None,
    *,
    limiter: bool = True,
) -> FastAPI:
    """Real dependency functions on test routes, MemoryStorage-backed."""
    app = FastAPI()
    install_exception_handlers(app)
    if limiter:
        app.state.rate_limiter = build_rate_limiter(
            settings.infra, storage=storage if storage is not None else MemoryStorage()
        )
    app.dependency_overrides[get_current_user_optional] = lambda: identity.user

    @app.post("/default", dependencies=[Depends(rate_limit_default)])
    async def default_route() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/login", dependencies=[Depends(rate_limit_login)])
    async def login_route() -> dict[str, bool]:
        return {"ok": True}

    @app.post(
        "/both",
        dependencies=[Depends(rate_limit_default), Depends(rate_limit_expensive)],
    )
    async def both_route() -> dict[str, bool]:
        return {"ok": True}

    return app


def test_limits_429_threshold_headers_and_detail() -> None:
    """N requests pass, the N+1th is a 429 with Retry-After and no X-RateLimit-*."""
    app = _limits_app(
        _limits_settings(infra={"ratelimit_default": "3/minute"}), _Identity()
    )
    with TestClient(app) as client:
        responses = [client.post("/default") for _ in range(4)]
    codes = [r.status_code for r in responses]
    assert codes == [200] * 3 + [429], codes
    last = responses[-1]
    assert _DETAIL_RE.fullmatch(last.json()["detail"])
    assert "retry-after" in {h.lower() for h in last.headers}
    assert not any(h.lower().startswith("x-ratelimit-") for h in last.headers)


def test_limits_per_user_isolation() -> None:
    """Two authenticated users are separate buckets."""
    identity = _Identity()
    identity.user = SimpleNamespace(id="user-a", username="alice")
    app = _limits_app(
        _limits_settings(infra={"ratelimit_default": "2/minute"}), identity
    )
    with TestClient(app) as client:
        codes_a = [client.post("/default").status_code for _ in range(3)]
        identity.user = SimpleNamespace(id="user-b", username="bob")
        code_b = client.post("/default").status_code
    assert codes_a == [200, 200, 429], codes_a
    assert code_b == 200


def _client(app: FastAPI, address: str) -> TestClient:
    return TestClient(app, client=(address, 50000))


@pytest.mark.parametrize("path", ["/default", "/login"])
def test_limits_ipv6_addresses_count_by_their_64_network(path: str) -> None:
    app = _limits_app(
        _limits_settings(
            infra={"ratelimit_default": "2/minute", "ratelimit_login": "2/minute"}
        ),
        _Identity(),
    )

    same = [
        _client(app, f"2001:db8:0:1::{host}").post(path).status_code
        for host in ("1", "2", "ffff")
    ]
    other = _client(app, "2001:db8:0:2::1").post(path).status_code

    assert same == [200, 200, 429]
    assert other == 200


def test_login_tier_counts_a_signed_in_caller_by_address() -> None:
    """Signing in to another account brings no new tries."""
    identity = _Identity()
    app = _limits_app(_limits_settings(infra={"ratelimit_login": "2/minute"}), identity)

    codes = []
    with TestClient(app) as client:
        for user in (None, "user-a", "user-b"):
            identity.user = user and SimpleNamespace(id=user, username=user)
            codes.append(client.post("/login").status_code)

    assert codes == [200, 200, 429]


def test_limits_multi_window_string_enforces_the_tighter_window() -> None:
    """With `5/minute;2/hour` the hour window 429s the third request."""
    app = _limits_app(
        _limits_settings(infra={"ratelimit_default": "5/minute;2/hour"}), _Identity()
    )
    with TestClient(app) as client:
        codes = [client.post("/default").status_code for _ in range(3)]
    assert codes == [200, 200, 429], codes


def test_limits_tier_stacking_increments_both_counters() -> None:
    """Default + expensive stacked: expensive 429s first, default still counts."""
    app = _limits_app(
        _limits_settings(
            infra={"ratelimit_default": "4/minute", "ratelimit_expensive": "2/minute"}
        ),
        _Identity(),
    )
    with TestClient(app) as client:
        both_codes = [client.post("/both").status_code for _ in range(3)]
        # The three /both requests each hit the default counter (the 429d one
        # included), so only one default request remains of a fresh key's four.
        default_codes = [client.post("/default").status_code for _ in range(2)]
    assert both_codes == [200, 200, 429], both_codes
    assert default_codes == [200, 429], default_codes


def test_limits_storage_error_fails_closed_with_503() -> None:
    class _BrokenStorage(MemoryStorage):
        async def acquire_sliding_window_entry(
            self, *args: object, **kwargs: object
        ) -> bool:
            raise StorageError(RuntimeError("redis down"))

    app = _limits_app(
        _limits_settings(infra={"ratelimit_default": "5/minute"}),
        _Identity(),
        storage=_BrokenStorage(),
    )
    with TestClient(app) as client:
        response = client.post("/default")
    assert response.status_code == 503
    assert response.json()["detail"] == (
        "Rate limiting temporarily unavailable. Please try again."
    )


async def test_closing_a_redis_limiter_disconnects_its_storage() -> None:
    """The storage draws its connections from the pool the limiter closes."""
    limiter = build_rate_limiter(_limits_settings().infra)
    pool = limiter.storage.bridge.storage.connection_pool
    connection = pool.make_connection()
    connection.disconnect = AsyncMock()
    pool._available_connections.append(connection)

    await limiter.aclose()

    connection.disconnect.assert_awaited_once()


async def test_closing_a_limiter_over_an_injected_storage_does_nothing() -> None:
    limiter = build_rate_limiter(_limits_settings().infra, storage=MemoryStorage())

    await limiter.aclose()


# --- real app assembly (create_app wiring) ------------------------------------


@pytest.fixture
def real_app(tmp_path):
    """create_app on an isolated sqlite DB, limiter off so no Redis is built.

    Tests that want enforcement set app.state.rate_limiter themselves. The
    dependencies read it at request time, so no reload tricks are needed.
    """

    def _make(**overrides: object) -> FastAPI:
        if overrides.get("mode", settings_module.current().mode) == "server":
            overrides = merged(
                {
                    "infra": {
                        "ratelimit_enabled": False,
                        "database_url": f"sqlite:///{tmp_path}/test.db",
                    }
                },
                overrides,
            )
        settings_override(**merged({"app": {"data_dir": str(tmp_path)}}, overrides))
        install_schema()
        return create_app(worker_factory=IdleWorker, require_local_token=False)

    return _make


def test_default_tier_covers_routes_mounted_by_create_app(real_app) -> None:
    """The router-level default tier reaches a real mounted API route."""
    app = real_app(
        infra={
            "redis_url": "redis://:pw@localhost:6379/0",
            "ratelimit_default": "3/minute",
        },
        mode="server",
    )
    app.state.rate_limiter = build_rate_limiter(
        settings_module.settings.infra, storage=MemoryStorage()
    )
    client = TestClient(app)
    codes = [client.get(f"{API_V1_PREFIX}/version/").status_code for _ in range(4)]
    assert codes == [200] * 3 + [429], codes


_EXPENSIVE_LIMIT = 3


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    return {
        "mode": "server",
        "infra": {"ratelimit_expensive": f"{_EXPENSIVE_LIMIT}/minute"},
    }


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((charts_router, ""),)


def test_expensive_route_enforces_the_configured_tier(app: FastAPI) -> None:
    """The chart render route answers 429 once settings.ratelimit_expensive is spent.

    Requests under the limit are 404s because the project id is invented, which
    proves the limiter ran before the handler body did.
    """
    limit = _EXPENSIVE_LIMIT
    app.state.rate_limiter = build_rate_limiter(
        settings_module.settings.infra, storage=MemoryStorage()
    )

    body = {
        "project_id": str(uuid.uuid4()),
        "definition": {
            "source": "statistics",
            "form": "bar",
            "networks": ["networks/x.record"],
            "query": {"metric": "optimal_capacity"},
        },
    }
    client = TestClient(app)
    responses = [client.post("/charts/render", json=body) for _ in range(limit + 1)]

    codes = [r.status_code for r in responses]
    assert codes == [404] * limit + [429], codes
    last = responses[-1]
    assert _DETAIL_RE.fullmatch(last.json()["detail"])
    assert "retry-after" in {h.lower() for h in last.headers}


def test_startup_refuses_an_unreachable_storage(
    real_app, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A limiter whose storage fails its health check refuses to serve.

    The refused start closes every client opened before the check.
    """
    closed: list[str] = []

    class _Log(MemorySessionLog):
        async def aclose(self) -> None:
            closed.append("session log")

    class _Pool:
        async def aclose(self) -> None:
            closed.append("rate limiter")

    class _DeadStorage(MemoryStorage):
        async def check(self) -> bool:
            return False

    cache_module.service.install(SimpleNamespace(close=lambda: closed.append("cache")))
    # The sqlite harness has no postgres or exec host for the infrastructure check.
    monkeypatch.setattr(boot, "check_server_infrastructure", lambda _settings: None)
    app = real_app(infra={"redis_url": "redis://:hunter2@redis:6379/0"}, mode="server")
    app.state.session_log = _Log()
    app.state.rate_limiter = replace(
        build_rate_limiter(settings_module.settings.infra, storage=_DeadStorage()),
        pool=_Pool(),
    )
    with (
        caplog.at_level(logging.DEBUG, logger=boot.__name__),
        pytest.raises(
            RuntimeError,
            match=r"^Rate limit storage unreachable at redis://:\*\*\*@redis:6379/0$",
        ),
        TestClient(app),
    ):
        pass

    assert closed == ["cache", "rate limiter", "session log"]
    stopped = [
        r.getMessage()
        for r in caplog.records
        if r.name == boot.__name__ and r.levelno == logging.DEBUG
    ]
    assert stopped == [
        "Stopped job nudge",
        "Stopped cache",
        "Stopped rate limiter",
        "Stopped session log",
        "Stopped database",
    ]


def test_an_unparsable_redis_url_is_refused_before_the_limiter_quotes_it(
    real_app,
) -> None:
    url = "redis://:hunter2/x@redis:6379/0"
    with pytest.raises(RuntimeError, match="PYPSA_APP_INFRA_REDIS_URL") as exc_info:
        real_app(mode="server", infra={"redis_url": url, "ratelimit_enabled": True})
    assert "hunter2" not in str(exc_info.value)


def test_disabled_settings_leave_the_limiter_unset(real_app) -> None:
    """ratelimit_active False leaves no limiter on app.state and requests unlimited."""
    app = real_app(mode="server", infra={"ratelimit_default": "1/minute"})
    assert app.state.rate_limiter is None
    client = TestClient(app)
    codes = [client.get(f"{API_V1_PREFIX}/version/").status_code for _ in range(5)]
    assert codes == [200] * 5, codes


# --- the store routes' own tier ------------------------------------------------


def _run_auth() -> tuple[uuid.UUID, dict[str, str]]:
    """A live run in a new project, and the header carrying its token."""
    with new_session() as db:
        run, token = live_run(db)
        return run.project_id, {"Authorization": f"Bearer {token}"}


@pytest.fixture
def store_app(real_app):
    """The real app, its limit tiers counted in memory."""

    def _make(**tiers: str) -> FastAPI:
        app = real_app(
            mode="server",
            infra={"redis_url": "redis://:pw@localhost:6379/0", **tiers},
        )
        app.state.rate_limiter = build_rate_limiter(
            settings_module.settings.infra, storage=MemoryStorage()
        )
        return app

    return _make


_POINTER = f"{API_V1_PREFIX}/store/pointers/absent"


def test_store_calls_count_per_run(store_app) -> None:
    client = TestClient(store_app(ratelimit_store="2/minute"))
    _, first = _run_auth()
    _, second = _run_auth()

    codes = [client.get(_POINTER, headers=first).status_code for _ in range(3)]

    assert codes == [404, 404, 429], codes
    assert client.get(_POINTER, headers=second).status_code == 404


def test_a_wrong_store_token_counts_by_address(store_app) -> None:
    app = store_app(ratelimit_store="2/minute")
    client = TestClient(app)
    wrong = {"Authorization": "Bearer nope"}

    codes = [
        client.get(_POINTER, headers=headers).status_code
        for headers in (wrong, {}, wrong)
    ]

    assert codes == [404, 404, 429], codes
    # A signed-in user counts apart from the address, unless a header is sent.
    app.dependency_overrides[get_current_user_optional] = lambda: _ALICE
    assert client.get(_POINTER).status_code == 404
    assert client.get(_POINTER, headers=wrong).status_code == 429


def test_store_calls_leave_the_default_count_untouched(store_app) -> None:
    client = TestClient(store_app(ratelimit_default="1/minute"))

    codes = [client.get(_POINTER).status_code for _ in range(3)]

    assert codes == [404] * 3, codes
    assert client.get(f"{API_V1_PREFIX}/version/").status_code == 200


def test_a_publish_still_counts_against_the_expensive_tier(store_app) -> None:
    client = TestClient(store_app(ratelimit_expensive="1/minute"))
    project_id, auth = _run_auth()
    url = f"{API_V1_PREFIX}/store/projects/{project_id}/snapshots"
    body = {"cause": "run", "base_version": 0, "files": []}

    first, second = [client.post(url, json=body, headers=auth) for _ in range(2)]

    assert first.status_code not in (422, 429), first.text
    assert second.status_code == 429


def test_a_store_call_resolves_its_token_once(store_app) -> None:
    client = TestClient(store_app())
    project_id, auth = _run_auth()

    with captured_statements() as statements:
        response = client.get(
            f"{API_V1_PREFIX}/store/projects/{project_id}/snapshots/current",
            headers=auth,
        )

    assert response.status_code != 401, response.text
    lookups = [
        e for e in statements.selects_from("runs") if "store_token_hash =" in e.sql
    ]
    assert len(lookups) == 1
