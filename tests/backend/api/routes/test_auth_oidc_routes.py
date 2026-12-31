"""The OIDC login/callback routes, redirect dance and JIT provisioning.

Exercised end-to-end through a TestClient, in-process HTTP against the real
routes (the bare-app pattern of tests/backend/api/routes/test_auth_routes.py),
with the IdP faked at the httpx transport via respx (tests/support/oidc.py) and sessions
via the fake_session_store fixture, which also backs the OIDC flow-state
store (its redis_client).
"""

import json
from collections.abc import Callable
from typing import Any
from uuid import UUID

import httpx
import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from limits.aio.storage import MemoryStorage
from sqlalchemy import func, select

from pypsa_app.backend.api.cookies import STATE_COOKIE_NAME
from pypsa_app.backend.api.error_handlers import install_exception_handlers
from pypsa_app.backend.api.ratelimit import build_rate_limiter
from pypsa_app.backend.api.routes.auth import router as auth_router
from pypsa_app.backend.api.routes.auth_oidc import router as oidc_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    FederatedIdentity,
    Project,
    ProjectMember,
    ProjectRole,
    User,
    UserRole,
    UserStatus,
)
from pypsa_app.backend.settings import SESSION_COOKIE_NAME, current
from tests.support.fakes.session_store import FakeSessionStore
from tests.support.oidc import (
    CLIENT_ID,
    CLIENT_SECRET,
    DISCOVERY_URL,
    ISSUER,
)
from tests.support.oidc import generate_rsa_key as _generate_rsa_key
from tests.support.oidc import id_token_claims as _id_token_claims
from tests.support.oidc import jwks_for as _jwks_for
from tests.support.oidc import mock_discovery as _mock_discovery
from tests.support.oidc import mock_jwks as _mock_jwks
from tests.support.oidc import mock_token as _mock_token
from tests.support.oidc import sign as _sign
from tests.support.schema import install_schema
from tests.support.settings import merged, settings_override
from tests.support.users import seed_user, signup_credits

DEFAULT_SUBJECT = "user-123"
DEFAULT_EMAIL = "user@example.com"


@pytest.fixture(scope="module")
def rsa_key() -> Any:
    return _generate_rsa_key()


@pytest.fixture
def jwks(rsa_key: Any) -> dict[str, Any]:
    return _jwks_for(rsa_key)


@pytest.fixture
def build_app(
    tmp_path,
    fake_session_store: FakeSessionStore,
) -> Callable[..., FastAPI]:
    """A bare app carrying the real auth + OIDC routers on an isolated sqlite DB."""

    def _make(**overrides: object) -> FastAPI:
        settings_override(
            **merged(
                {
                    "mode": "server",
                    "infra": {"database_url": f"sqlite:///{tmp_path}/test.db"},
                    "app": {"data_dir": str(tmp_path), "base_url": "http://localhost"},
                    "auth": {
                        "oidc_issuer_url": ISSUER,
                        "oidc_client_id": CLIENT_ID,
                        "oidc_client_secret": CLIENT_SECRET,
                    },
                },
                overrides,
            )
        )
        install_schema()

        app = FastAPI()
        install_exception_handlers(app)
        app.include_router(auth_router, prefix="/auth")
        app.include_router(oidc_router, prefix="/auth/oidc")
        return app

    return _make


def _user_count() -> int:
    with new_session() as s:
        return s.scalar(select(func.count()).select_from(User)) or 0


def _get_user(user_id: UUID) -> User:
    with new_session() as s:
        user = s.get(User, user_id)
        assert user is not None
        s.expunge(user)
        return user


def _login_and_get_state(client: TestClient, *, next_path: str | None = None) -> str:
    params = {"next": next_path} if next_path is not None else {}
    res = client.get("/auth/oidc/login", params=params, follow_redirects=False)
    assert res.status_code == 307
    return res.cookies[STATE_COOKIE_NAME]


def _assert_state_cookie_cleared(res: Any) -> None:
    """The response expires the state cookie, whatever else it sets."""
    cleared = [
        h
        for h in res.headers.get_list("set-cookie")
        if h.startswith(f"{STATE_COOKIE_NAME}=") and "max-age=0" in h.lower()
    ]
    assert len(cleared) == 1, res.headers.get_list("set-cookie")


def _flow_nonce(store: FakeSessionStore, state: str) -> str:
    raw = store.redis_client.get(f"oidc_state:{state}")
    assert raw is not None
    return json.loads(raw)["nonce"]


def _complete_callback(
    client: TestClient,
    store: FakeSessionStore,
    state: str,
    rsa_key: Any,
    *,
    code: str = "auth-code",
    **claim_overrides: Any,
) -> Any:
    nonce = _flow_nonce(store, state)
    id_token = _sign(rsa_key, _id_token_claims(nonce=nonce, **claim_overrides))
    _mock_token(id_token)
    return client.get(
        f"/auth/oidc/callback?code={code}&state={state}", follow_redirects=False
    )


# --- login --------------------------------------------------------------------


@respx.mock
def test_login_redirect_carries_state_cookie_and_idp_url(
    build_app: Callable[..., FastAPI],
) -> None:
    _mock_discovery()
    app = build_app()

    res = TestClient(app).get("/auth/oidc/login", follow_redirects=False)

    assert res.status_code == 307
    assert res.headers["location"].startswith(f"{ISSUER}/authorize")
    assert STATE_COOKIE_NAME in res.cookies
    set_cookie = res.headers["set-cookie"].lower()
    assert "httponly" in set_cookie
    assert "samesite=lax" in set_cookie
    assert "max-age=600;" in set_cookie
    assert f"state={res.cookies[STATE_COOKIE_NAME]}" in res.headers["location"]


@respx.mock
def test_login_with_unreachable_idp_redirects_oidc_failed(
    build_app: Callable[..., FastAPI],
) -> None:
    """build_login_redirect's OIDCError must not escape as a raw 500.

    The browser is mid-navigation here, same as at the callback, so a dead
    IdP has to land on the SPA's own error page, not a JSON error body.
    """
    respx.get(DISCOVERY_URL).mock(side_effect=httpx.ConnectError("boom"))
    app = build_app()

    res = TestClient(app).get("/auth/oidc/login", follow_redirects=False)

    assert res.status_code == 307
    assert res.headers["location"] == "/login?error=oidc_failed"
    assert SESSION_COOKIE_NAME not in res.cookies


@respx.mock
def test_an_sso_start_that_is_not_a_navigation_spends_no_login_budget(
    build_app: Callable[..., FastAPI],
) -> None:
    _mock_discovery()
    app = build_app(infra={"ratelimit_login": "2/minute"})
    app.state.rate_limiter = build_rate_limiter(current().infra, MemoryStorage())
    client = TestClient(app, follow_redirects=False)

    for _ in range(3):
        refused = client.get("/auth/oidc/login", headers={"sec-fetch-dest": "image"})
        assert refused.status_code == 403
        assert "set-cookie" not in refused.headers

    navigated = client.get("/auth/oidc/login", headers={"sec-fetch-dest": "document"})
    assert navigated.status_code == 307
    assert client.get("/auth/oidc/login").status_code == 307
    assert client.get("/auth/oidc/login").status_code == 429


# --- callback -------------------------------------------------------------------


@respx.mock
def test_full_callback_signs_in_returning_user(
    build_app: Callable[..., FastAPI],
    fake_session_store: FakeSessionStore,
    rsa_key: Any,
    jwks: dict[str, Any],
) -> None:
    _mock_discovery()
    _mock_jwks(jwks)
    app = build_app()
    seed_user(username="alice", email=DEFAULT_EMAIL, identity=(ISSUER, DEFAULT_SUBJECT))

    client = TestClient(app)
    state = _login_and_get_state(client, next_path="/projects")
    res = _complete_callback(client, fake_session_store, state, rsa_key)

    assert res.status_code == 307
    assert res.headers["location"] == "/projects"
    assert SESSION_COOKIE_NAME in res.cookies
    _assert_state_cookie_cleared(res)

    me = client.get("/auth/me")
    assert me.status_code == 200
    assert me.json()["username"] == "alice"
    assert me.json()["last_login"] is not None


_LINKED = {"identity": (ISSUER, DEFAULT_SUBJECT)}
_OTHER_CASE = DEFAULT_EMAIL.upper()


@respx.mock
@pytest.mark.parametrize(
    ("auth", "stored", "claims", "error"),
    [
        ({"oidc_jit_enabled": False}, None, {}, "provisioning_disabled"),
        ({}, None, {"email_verified": False}, "email_unverified"),
        ({}, {**_LINKED, "status": UserStatus.DISABLED}, {}, "account_disabled"),
        ({}, {**_LINKED, "status": UserStatus.PENDING}, {}, "account_pending"),
        ({}, {"email": DEFAULT_EMAIL}, {}, "email_conflict"),
        ({}, {"email": DEFAULT_EMAIL}, {"email": _OTHER_CASE}, "email_conflict"),
        ({}, {"email": _OTHER_CASE}, {"email": _OTHER_CASE}, "email_conflict"),
    ],
    ids=[
        "jit-off",
        "unverified-email",
        "disabled",
        "pending",
        "email-taken",
        "email-taken-idp-case",
        "email-taken-stored-case",
    ],
)
def test_a_refused_callback_names_its_code_and_opens_nothing(
    build_app: Callable[..., FastAPI],
    fake_session_store: FakeSessionStore,
    rsa_key: Any,
    jwks: dict[str, Any],
    auth: dict[str, Any],
    stored: dict[str, Any] | None,
    claims: dict[str, Any],
    error: str,
) -> None:
    _mock_discovery()
    _mock_jwks(jwks)
    app = build_app(auth=auth)
    if stored is not None:
        seed_user(username="taken", **stored)
    before = _user_count()

    client = TestClient(app)
    state = _login_and_get_state(client)
    res = _complete_callback(client, fake_session_store, state, rsa_key, **claims)

    assert res.status_code == 307
    assert res.headers["location"] == f"/login?error={error}"
    _assert_state_cookie_cleared(res)
    assert SESSION_COOKIE_NAME not in res.cookies
    assert not fake_session_store._sessions
    assert _user_count() == before


@respx.mock
def test_first_login_jit_provisions_pending_and_redirects_with_account_pending(
    build_app: Callable[..., FastAPI],
    fake_session_store: FakeSessionStore,
    rsa_key: Any,
    jwks: dict[str, Any],
) -> None:
    _mock_discovery()
    _mock_jwks(jwks)
    app = build_app()

    client = TestClient(app)
    state = _login_and_get_state(client)
    res = _complete_callback(client, fake_session_store, state, rsa_key)

    assert res.status_code == 307
    assert res.headers["location"] == "/login?error=account_pending"
    assert SESSION_COOKIE_NAME not in res.cookies

    with new_session() as s:
        user = s.scalar(select(User).where(User.email == DEFAULT_EMAIL))
        assert user is not None
        assert user.status == UserStatus.PENDING
        assert user.role == UserRole.MEMBER
        assert user.password_hash is None
        identity = s.scalar(
            select(FederatedIdentity).where(
                FederatedIdentity.issuer == ISSUER,
                FederatedIdentity.subject == DEFAULT_SUBJECT,
            )
        )
        assert identity is not None
        assert identity.user_id == user.id
        # JIT provisioning leaves the user with zero projects.
        owned = s.scalar(
            select(Project)
            .join(ProjectMember, ProjectMember.project_id == Project.id)
            .where(
                ProjectMember.user_id == user.id,
                ProjectMember.role == ProjectRole.OWNER,
            )
        )
        assert owned is None


@respx.mock
def test_only_the_first_sso_login_gives_the_signup_credit(
    build_app: Callable[..., FastAPI],
    fake_session_store: FakeSessionStore,
    rsa_key: Any,
    jwks: dict[str, Any],
) -> None:
    _mock_discovery()
    _mock_jwks(jwks)
    client = TestClient(build_app(billing={"enabled": True, "signup_credit": 10}))

    for _ in range(2):
        state = _login_and_get_state(client)
        res = _complete_callback(client, fake_session_store, state, rsa_key)
        assert res.headers["location"] == "/login?error=account_pending"

    with new_session() as s:
        user_id = s.scalar(select(User.id).where(User.email == DEFAULT_EMAIL))
        assert signup_credits(s) == [(user_id, 10_000_000)]


@respx.mock
def test_jit_suffixes_a_username_taken_in_another_case(
    build_app: Callable[..., FastAPI],
    fake_session_store: FakeSessionStore,
    rsa_key: Any,
    jwks: dict[str, Any],
) -> None:
    _mock_discovery()
    _mock_jwks(jwks)
    app = build_app()
    seed_user(username="Alice", email="local@example.com", role=UserRole.MEMBER)

    client = TestClient(app)
    state = _login_and_get_state(client)
    _complete_callback(
        client, fake_session_store, state, rsa_key, preferred_username="alice"
    )

    with new_session() as s:
        username = s.scalar(select(User.username).where(User.email == DEFAULT_EMAIL))
    assert username is not None
    assert username.startswith("alice-")
    assert len(username) == len("alice-") + 4


@respx.mock
def test_initial_admin_match_provisions_admin_and_signs_in(
    build_app: Callable[..., FastAPI],
    fake_session_store: FakeSessionStore,
    rsa_key: Any,
    jwks: dict[str, Any],
) -> None:
    _mock_discovery()
    _mock_jwks(jwks)
    app = build_app(auth={"oidc_initial_admin": DEFAULT_SUBJECT})

    client = TestClient(app)
    state = _login_and_get_state(client)
    res = _complete_callback(client, fake_session_store, state, rsa_key)

    assert res.status_code == 307
    assert res.headers["location"] == "/"
    assert SESSION_COOKIE_NAME in res.cookies

    with new_session() as s:
        user = s.scalar(select(User).where(User.email == DEFAULT_EMAIL))
        assert user is not None
        assert user.role == UserRole.ADMIN


@respx.mock
def test_state_mismatch_rejected(
    build_app: Callable[..., FastAPI],
    fake_session_store: FakeSessionStore,
) -> None:
    _mock_discovery()
    app = build_app()
    before = _user_count()

    client = TestClient(app)
    _login_and_get_state(client)

    res = client.get(
        "/auth/oidc/callback?code=auth-code&state=not-the-real-state",
        follow_redirects=False,
    )

    assert res.status_code == 307
    assert res.headers["location"] == "/login?error=oidc_failed"
    assert SESSION_COOKIE_NAME not in res.cookies

    # A cookie that agrees does not make up for a state the app never issued.
    client = TestClient(app, cookies={STATE_COOKIE_NAME: "never-issued"})
    res = client.get(
        "/auth/oidc/callback?code=auth-code&state=never-issued", follow_redirects=False
    )

    assert res.status_code == 307
    assert res.headers["location"] == "/login?error=oidc_failed"
    assert SESSION_COOKIE_NAME not in res.cookies
    assert _user_count() == before
    _assert_state_cookie_cleared(res)


@respx.mock
def test_idp_error_param_redirects_error_oidc_failed_and_clears_state(
    build_app: Callable[..., FastAPI],
) -> None:
    _mock_discovery()
    app = build_app()

    client = TestClient(app)
    state = _login_and_get_state(client)
    res = client.get(
        f"/auth/oidc/callback?error=access_denied&state={state}",
        follow_redirects=False,
    )

    assert res.status_code == 307
    assert res.headers["location"] == "/login?error=oidc_failed"
    _assert_state_cookie_cleared(res)


@respx.mock
@pytest.mark.parametrize(
    "unsafe_next",
    [
        "https://evil.example/steal",
        "//evil.example/steal",
        "/\\evil.example/steal",
    ],
    ids=["absolute", "protocol-relative", "backslash"],
)
def test_absolute_next_url_is_ignored(
    build_app: Callable[..., FastAPI],
    fake_session_store: FakeSessionStore,
    rsa_key: Any,
    jwks: dict[str, Any],
    unsafe_next: str,
) -> None:
    _mock_discovery()
    _mock_jwks(jwks)
    app = build_app()
    seed_user(
        username="alice",
        email=DEFAULT_EMAIL,
        role=UserRole.MEMBER,
        identity=(ISSUER, DEFAULT_SUBJECT),
    )

    client = TestClient(app)
    state = _login_and_get_state(client, next_path=unsafe_next)
    res = _complete_callback(client, fake_session_store, state, rsa_key)

    assert res.status_code == 307
    assert res.headers["location"] == "/"


@respx.mock
@pytest.mark.parametrize(
    ("length", "stored_length"),
    [(2048, 2048), (2049, 1)],
    ids=["at-limit", "over-limit"],
)
def test_login_stores_next_only_up_to_2048_characters(
    build_app: Callable[..., FastAPI],
    fake_session_store: FakeSessionStore,
    length: int,
    stored_length: int,
) -> None:
    _mock_discovery()
    client = TestClient(build_app())
    next_path = "/" + "a" * (length - 1)

    res = client.get(
        "/auth/oidc/login", params={"next": next_path}, follow_redirects=False
    )

    assert res.status_code == 307
    assert res.headers["location"].startswith(f"{ISSUER}/")
    raw = fake_session_store.redis_client.get(
        f"oidc_state:{res.cookies[STATE_COOKIE_NAME]}"
    )
    assert json.loads(raw)["next_path"] == next_path[:stored_length]


@respx.mock
def test_a_linked_identity_wins_over_its_email(
    build_app: Callable[..., FastAPI],
    fake_session_store: FakeSessionStore,
    rsa_key: Any,
    jwks: dict[str, Any],
) -> None:
    _mock_discovery()
    _mock_jwks(jwks)
    app = build_app()
    user_id = seed_user(
        username="alice",
        email="original@example.com",
        role=UserRole.MEMBER,
        identity=(ISSUER, DEFAULT_SUBJECT),
    )

    client = TestClient(app)
    state = _login_and_get_state(client)
    res = _complete_callback(
        client,
        fake_session_store,
        state,
        rsa_key,
        email="changed@example.com",
        email_verified=False,
    )

    assert res.status_code == 307
    assert res.headers["location"] == "/"
    assert SESSION_COOKIE_NAME in res.cookies

    me = client.get("/auth/me")
    assert me.status_code == 200
    assert me.json()["username"] == "alice"

    stored = _get_user(user_id)
    assert stored.email == "original@example.com"


# --- __Host- cookie names -----------------------------------------------------

_HTTPS = "https://testserver"


@respx.mock
def test_an_sso_round_trip_over_https_uses_the_host_prefixed_cookies(
    build_app: Callable[..., FastAPI],
    fake_session_store: FakeSessionStore,
    rsa_key: Any,
    jwks: dict[str, Any],
) -> None:
    _mock_discovery()
    _mock_jwks(jwks)
    app = build_app(
        app={"base_url": _HTTPS}, auth={"oidc_initial_admin": DEFAULT_SUBJECT}
    )

    client = TestClient(app, base_url=_HTTPS)
    start = client.get("/auth/oidc/login", follow_redirects=False)
    state = start.cookies["__Host-pypsa_oidc_state"]
    res = _complete_callback(client, fake_session_store, state, rsa_key)

    assert res.headers["location"] == "/"
    assert set(client.cookies) == {"__Host-pypsa_session"}
    assert client.get("/auth/me").status_code == 200


def test_an_https_deployment_ignores_the_unprefixed_session_cookie(
    build_app: Callable[..., FastAPI],
    fake_session_store: FakeSessionStore,
) -> None:
    """A sibling subdomain can plant `pypsa_session`, but no `__Host-` cookie."""
    app = build_app(app={"base_url": _HTTPS})
    victim = seed_user(username="victim", email="victim@example.com")
    attacker = seed_user(username="attacker", email="attacker@example.com")
    own = fake_session_store.create_session(victim)
    planted = fake_session_store.create_session(attacker)
    client = TestClient(app, base_url=_HTTPS)

    alone = client.get("/auth/me", headers={"Cookie": f"pypsa_session={planted}"})
    both = client.get(
        "/auth/me",
        headers={
            "Cookie": f"__Host-pypsa_session={own}; pypsa_session={planted}",
        },
    )

    assert alone.status_code == 401
    assert both.json()["username"] == "victim"
