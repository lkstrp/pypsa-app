"""The public auth API: setup, register, login, logout, me, password change.

Exercised end-to-end through a TestClient so the session cookie set on one
response actually authenticates the next request, using the in-memory
fake_session_store standing in for Redis.
"""

import threading
import time
from collections.abc import Callable

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from limits.aio.storage import MemoryStorage
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.api.error_handlers import install_exception_handlers
from pypsa_app.backend.api.ratelimit import build_rate_limiter
from pypsa_app.backend.api.routes.admin import router as admin_router
from pypsa_app.backend.api.routes.auth import router as auth_router
from pypsa_app.backend.api.routes.version import router as version_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import ConflictError
from pypsa_app.backend.filehost.listener import configured_origin
from pypsa_app.backend.main import create_app
from pypsa_app.backend.migrations import run_migrations
from pypsa_app.backend.models import User, UserRole, UserStatus
from pypsa_app.backend.schemas.auth import SetupRequest
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.accounts import auth as auth_service
from pypsa_app.backend.settings import API_V1_PREFIX, SESSION_COOKIE_NAME, Settings
from tests.support.mail import FakeSmtp
from tests.support.settings import merged, settings_override
from tests.support.users import GOOD_PASSWORD, seed_user
from tests.support.worker import IdleWorker

# oidc_only needs a complete OIDC configuration to parse.
_OIDC = {
    "auth": {
        "oidc_issuer_url": "https://idp.example.com",
        "oidc_client_id": "client",
        "oidc_client_secret": "secret",
    }
}


@pytest.fixture
def build_app(
    tmp_path,
    fake_session_store,
) -> Callable[..., FastAPI]:
    """Build a FastAPI app on an isolated sqlite DB with the real auth flow.

    Unlike the `app` world it neither seeds a user nor overrides identity, so the
    session cookie is what actually authenticates. The bare app carries no
    rate_limiter state, so the routes' rate-limit dependencies no-op.
    """

    def _make(**overrides: object) -> FastAPI:
        config = merged({"mode": "server"}, overrides)
        if config["mode"] == "server":
            config = merged(
                config, {"infra": {"database_url": f"sqlite:///{tmp_path}/test.db"}}
            )
        settings = settings_override(
            **merged({"app": {"data_dir": str(tmp_path)}}, config)
        )
        run_migrations()

        app = FastAPI()
        # /version reads the origin create_app seeds.
        app.state.file_host_origin = configured_origin(settings)
        install_exception_handlers(app)
        app.include_router(auth_router, prefix="/auth")
        app.include_router(version_router, prefix="/version")
        return app

    return _make


# --- setup ------------------------------------------------------------------


def test_setup_creates_the_first_admin_when_empty(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app()

    res = TestClient(app).post(
        "/auth/setup",
        json={
            "username": "root",
            "email": "root@example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 201
    body = res.json()
    assert body["username"] == "root"
    assert body["email"] == "root@example.com"
    assert body["role"] == "admin"
    assert "password_hash" not in body


def test_setup_conflicts_once_a_user_exists(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app()
    seed_user(username="someone", password=GOOD_PASSWORD)

    res = TestClient(app).post(
        "/auth/setup",
        json={
            "username": "root",
            "email": "root@example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 409


_SETUP_BODY = {
    "username": "root",
    "email": "root@example.com",
    "password": GOOD_PASSWORD,
}


def test_setup_conflicts_for_a_signed_in_caller(
    build_app: Callable[..., FastAPI],
) -> None:
    """The login rate limit reads the optional user before setup takes the lock."""
    app = build_app()
    seed_user(username="alice", email="alice@example.com", password=GOOD_PASSWORD)
    client = TestClient(app)

    login = client.post(
        "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
    )
    assert login.status_code == 200

    assert client.post("/auth/setup", json=_SETUP_BODY).status_code == 409


def test_closed_setup_does_not_wait_on_a_writer(
    build_app: Callable[..., FastAPI],
) -> None:
    """A closed setup answers 409 without queueing behind SQLite's write lock."""
    app = build_app()
    seed_user(username="someone", password=GOOD_PASSWORD)
    holder = new_session()
    try:
        if holder.get_bind().dialect.name != "sqlite":
            pytest.skip("SQLite's single write lock")
        holder.connection().exec_driver_sql("BEGIN IMMEDIATE")

        started = time.monotonic()
        res = TestClient(app).post("/auth/setup", json=_SETUP_BODY)
        elapsed = time.monotonic() - started

        assert res.status_code == 409
        assert elapsed < 5
    finally:
        holder.rollback()
        holder.close()


def test_setup_ignores_the_passwordless_system_user(
    build_app: Callable[..., FastAPI],
) -> None:
    """A DB that once ran local mode must still reach first-run setup."""
    app = build_app()
    seed_user(username="system", password=None, role=UserRole.ADMIN)

    with TestClient(app) as client:
        version = client.get("/version/")
        assert version.json()["auth"]["setup_required"] is True

        res = client.post(
            "/auth/setup",
            json={
                "username": "root",
                "email": "root@example.com",
                "password": GOOD_PASSWORD,
            },
        )

    assert res.status_code == 201
    assert res.json()["role"] == "admin"


def test_setup_conflicts_once_a_federated_admin_exists(
    build_app: Callable[..., FastAPI],
) -> None:
    """An admin who signs in through the identity provider closes setup."""
    app = build_app()
    seed_user(
        username="oidc-admin",
        role=UserRole.ADMIN,
        identity=("https://idp.example.com", "a"),
    )

    with TestClient(app) as client:
        version = client.get("/version/")
        assert version.json()["auth"]["setup_required"] is False

        res = client.post(
            "/auth/setup",
            json={
                "username": "intruder",
                "email": "intruder@example.com",
                "password": GOOD_PASSWORD,
            },
        )

    assert res.status_code == 409


def test_setup_stays_open_with_only_pending_federated_members(
    build_app: Callable[..., FastAPI],
) -> None:
    """Pending OIDC members need a first admin to approve them."""
    app = build_app()
    seed_user(
        username="oidc-member",
        status=UserStatus.PENDING,
        identity=("https://idp.example.com", "m"),
    )

    res = TestClient(app).post(
        "/auth/setup",
        json={
            "username": "root",
            "email": "root@example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 201


def test_concurrent_setups_create_one_admin(db: Session) -> None:
    """Two setups racing past the eligibility check leave a single admin."""
    barrier = threading.Barrier(2)

    def _gate(*_: object) -> None:
        # Without the setup lock both threads reach the flush before either commits.
        try:
            barrier.wait(timeout=2)
        except threading.BrokenBarrierError:
            pass

    outcomes: list[object] = []

    def _setup(name: str) -> None:
        body = SetupRequest(
            username=name, email=f"{name}@example.com", password=GOOD_PASSWORD
        )
        with new_session() as s:
            event.listen(s, "before_flush", _gate)
            try:
                auth_service.setup(s, body)
                outcomes.append("created")
            except ConflictError as e:
                outcomes.append(e)

    threads = [threading.Thread(target=_setup, args=(n,)) for n in ("one", "two")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    admins = db.scalar(
        select(func.count())
        .select_from(User)
        .where(User.role == UserRole.ADMIN, User.password_hash.is_not(None))
    )
    assert admins == 1
    assert outcomes.count("created") == 1
    assert sum(isinstance(o, ConflictError) for o in outcomes) == 1


def test_setup_cookie_authenticates_me(build_app: Callable[..., FastAPI]) -> None:
    app = build_app()
    with TestClient(app) as client:
        setup = client.post(
            "/auth/setup",
            json={
                "username": "root",
                "email": "root@example.com",
                "password": GOOD_PASSWORD,
            },
        )
        assert setup.status_code == 201
        assert SESSION_COOKIE_NAME in setup.cookies

        me = client.get("/auth/me")

    assert me.status_code == 200
    assert me.json()["username"] == "root"


def test_me_carries_the_role_and_no_permissions(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app()
    with TestClient(app) as client:
        client.post(
            "/auth/setup",
            json={
                "username": "root",
                "email": "root@example.com",
                "password": GOOD_PASSWORD,
            },
        )

        me = client.get("/auth/me")

    assert me.json()["role"] == UserRole.ADMIN.value
    assert "permissions" not in me.json()


def test_setup_too_short_password_is_422(build_app: Callable[..., FastAPI]) -> None:
    app = build_app()

    res = TestClient(app).post(
        "/auth/setup",
        json={"username": "root", "email": "root@example.com", "password": "short"},
    )

    assert res.status_code == 422


# --- register ---------------------------------------------------------------


def test_register_is_403_when_disabled(build_app: Callable[..., FastAPI]) -> None:
    app = build_app(auth={"registration_enabled": False})

    res = TestClient(app).post(
        "/auth/register",
        json={
            "username": "newbie",
            "email": "n@example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 403


def test_register_creates_a_pending_user_when_approval_is_on(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app(
        auth={
            "registration_enabled": True,
            "registration_verify_email": False,
            "registration_approval": True,
        }
    )

    res = TestClient(app).post(
        "/auth/register",
        json={
            "username": "newbie",
            "email": "n@example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 201
    assert res.json() == {"outcome": "pending"}
    # No session cookie: a pending account cannot sign in.
    assert SESSION_COOKIE_NAME not in res.cookies


def test_register_creates_an_active_user_when_approval_is_off(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app(
        auth={
            "registration_enabled": True,
            "registration_verify_email": False,
            "registration_approval": False,
        }
    )

    res = TestClient(app).post(
        "/auth/register",
        json={
            "username": "newbie",
            "email": "n@example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 201
    assert res.json() == {"outcome": "active"}


def test_login_tier_429s_before_password_verification(
    build_app: Callable[..., FastAPI],
) -> None:
    """The sixth login attempt is a 429 while the first five are 401s."""
    app = build_app(infra={"ratelimit_login": "5/minute"})
    app.state.rate_limiter = build_rate_limiter(
        settings_module.settings.infra, storage=MemoryStorage()
    )
    seed_user(username="victim", password=GOOD_PASSWORD)

    client = TestClient(app)
    body = {"identifier": "victim", "password": "wrong-password"}
    codes = [client.post("/auth/login", json=body).status_code for _ in range(6)]

    assert codes == [401] * 5 + [429], codes


def test_register_duplicate_username_is_409(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app(
        auth={"registration_enabled": True, "registration_verify_email": False}
    )
    seed_user(username="taken", email="taken@example.com", password=GOOD_PASSWORD)

    res = TestClient(app).post(
        "/auth/register",
        json={
            "username": "taken",
            "email": "other@example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 409


@pytest.mark.parametrize("username", ["TAKEN", "Taken", "taken ", " taken"])
def test_register_case_or_whitespace_variant_is_409(
    build_app: Callable[..., FastAPI], username: str
) -> None:
    app = build_app(
        auth={"registration_enabled": True, "registration_verify_email": False}
    )
    seed_user(username="taken", email="taken@example.com", password=GOOD_PASSWORD)

    res = TestClient(app).post(
        "/auth/register",
        json={
            "username": username,
            "email": "other@example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 409
    with new_session() as s:
        assert s.scalar(select(func.count()).select_from(User)) == 1


def test_register_lowercases_the_email(build_app: Callable[..., FastAPI]) -> None:
    app = build_app(
        auth={"registration_enabled": True, "registration_verify_email": False}
    )

    res = TestClient(app).post(
        "/auth/register",
        json={"username": "bob", "email": "Bob@X.org", "password": GOOD_PASSWORD},
    )

    assert res.status_code == 201
    with new_session() as s:
        assert s.scalar(select(User.email).where(User.username == "bob")) == "bob@x.org"


def test_register_mixed_case_email_collides_with_a_lowercase_user(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app(
        auth={"registration_enabled": True, "registration_verify_email": False}
    )
    seed_user(username="taken", email="dup@example.com", password=GOOD_PASSWORD)

    res = TestClient(app).post(
        "/auth/register",
        json={
            "username": "fresh",
            "email": "Dup@Example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 409


@pytest.mark.parametrize(
    "username",
    ["   ", "al ice", "al\tice", "al\nice", "al\x07ice", "al\u200bice", "al@ice"],
)
def test_register_blank_or_invalid_username_is_422(
    build_app: Callable[..., FastAPI], username: str
) -> None:
    app = build_app(
        auth={"registration_enabled": True, "registration_verify_email": False}
    )

    res = TestClient(app).post(
        "/auth/register",
        json={
            "username": username,
            "email": "n@example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 422
    with new_session() as s:
        assert s.scalar(select(func.count()).select_from(User)) == 0


def test_register_keeps_the_typed_case_of_the_username(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app(
        auth={"registration_enabled": True, "registration_verify_email": False}
    )

    res = TestClient(app).post(
        "/auth/register",
        json={
            "username": " Alice ",
            "email": "a@example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 201
    with new_session() as s:
        assert s.scalars(select(User.username)).all() == ["Alice"]


def test_setup_strips_the_username(build_app: Callable[..., FastAPI]) -> None:
    res = TestClient(build_app()).post(
        "/auth/setup",
        json={
            "username": "  root  ",
            "email": "root@example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 201
    assert res.json()["username"] == "root"


def test_setup_invalid_username_is_422(build_app: Callable[..., FastAPI]) -> None:
    res = TestClient(build_app()).post(
        "/auth/setup",
        json={
            "username": "admin user",
            "email": "root@example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 422


def test_setup_lowercases_the_email(build_app: Callable[..., FastAPI]) -> None:
    app = build_app()

    res = TestClient(app).post(
        "/auth/setup",
        json={
            "username": "root",
            "email": "Root@Example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 201
    assert res.json()["email"] == "root@example.com"


def test_register_duplicate_email_is_409(build_app: Callable[..., FastAPI]) -> None:
    app = build_app(
        auth={"registration_enabled": True, "registration_verify_email": False}
    )
    seed_user(username="taken", email="dup@example.com", password=GOOD_PASSWORD)

    res = TestClient(app).post(
        "/auth/register",
        json={
            "username": "fresh",
            "email": "dup@example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 409


def test_register_notifies_admins_with_string_emails(
    build_app: Callable[..., FastAPI],
    smtp: FakeSmtp,
) -> None:
    """The pending-signup notice goes to real admin addresses, read at send time."""
    app = build_app(
        auth={
            "registration_enabled": True,
            "registration_verify_email": False,
            "smtp_host": "smtp.example.com",
        }
    )
    seed_user(
        username="boss",
        role=UserRole.ADMIN,
        email="boss@example.com",
        password=GOOD_PASSWORD,
    )
    seed_user(
        username="mute-admin", role=UserRole.ADMIN, email=None, password=GOOD_PASSWORD
    )

    res = TestClient(app).post(
        "/auth/register",
        json={
            "username": "newbie",
            "email": "n@example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 201
    smtp.drain()
    (mail,) = smtp.sent
    assert mail["To"] == "boss@example.com"
    assert "newbie" in mail.get_body(preferencelist=("plain",)).get_content()


def test_register_without_admins_sends_no_notification(
    build_app: Callable[..., FastAPI],
    smtp: FakeSmtp,
) -> None:
    app = build_app(
        auth={
            "registration_enabled": True,
            "registration_verify_email": False,
            "smtp_host": "smtp.example.com",
        }
    )

    res = TestClient(app).post(
        "/auth/register",
        json={
            "username": "newbie",
            "email": "n@example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 201
    smtp.drain()
    assert smtp.sent == []


# --- email verification -----------------------------------------------------

_SIGNUP = {
    "username": "newbie",
    "email": "n@example.com",
    "password": GOOD_PASSWORD,
}


def _verifying_app(build_app: Callable[..., FastAPI], **overrides: object) -> FastAPI:
    return build_app(
        **merged(
            {
                "auth": {
                    "registration_enabled": True,
                    "registration_verify_email": True,
                    "smtp_host": "smtp.example.com",
                    "smtp_from_address": "noreply@example.com",
                }
            },
            overrides,
        )
    )


def test_register_with_verification_is_202_and_sends_a_link(
    build_app: Callable[..., FastAPI], smtp: FakeSmtp
) -> None:
    client = TestClient(_verifying_app(build_app))

    res = client.post("/auth/register", json=_SIGNUP)

    assert res.status_code == 202
    assert res.json() == {"outcome": "verify_email"}
    assert smtp.sent == []
    smtp.drain()
    (mail,) = smtp.sent
    assert mail["To"] == "n@example.com"
    assert "newbie" in mail.get_body(preferencelist=("plain",)).get_content()
    assert smtp.token()
    with new_session() as s:
        assert s.scalar(select(func.count()).select_from(User)) == 0


def test_register_existing_email_gets_the_same_body_and_a_notice(
    build_app: Callable[..., FastAPI], smtp: FakeSmtp
) -> None:
    client = TestClient(_verifying_app(build_app))
    seed_user(username="owner", email="n@example.com", password=GOOD_PASSWORD)

    res = client.post("/auth/register", json=_SIGNUP)

    assert res.status_code == 202
    assert res.json() == {"outcome": "verify_email"}
    smtp.drain()
    (mail,) = smtp.sent
    assert mail["To"] == "n@example.com"
    assert "token=" not in mail.get_body(preferencelist=("plain",)).get_content()


def test_register_with_verification_taken_username_is_409(
    build_app: Callable[..., FastAPI], smtp: FakeSmtp
) -> None:
    client = TestClient(_verifying_app(build_app))
    seed_user(username="newbie", email="other@example.com", password=GOOD_PASSWORD)

    assert client.post("/auth/register", json=_SIGNUP).status_code == 409


@pytest.mark.parametrize(
    ("approval", "status", "notified"),
    [(False, "active", False), (True, "pending", True)],
)
def test_verify_creates_the_user(
    build_app: Callable[..., FastAPI],
    smtp: FakeSmtp,
    *,
    approval: bool,
    status: str,
    notified: bool,
) -> None:
    client = TestClient(
        _verifying_app(build_app, auth={"registration_approval": approval})
    )
    seed_user(
        username="boss",
        role=UserRole.ADMIN,
        email="boss@example.com",
        password=GOOD_PASSWORD,
    )
    client.post("/auth/register", json=_SIGNUP)
    token = smtp.deliver_token()
    smtp.sent.clear()

    res = client.post("/auth/verify", json={"token": token, "password": GOOD_PASSWORD})

    assert res.status_code == 200
    assert res.json() == {"status": status}
    assert SESSION_COOKIE_NAME not in res.cookies
    smtp.drain()
    assert [m["To"] for m in smtp.sent] == (["boss@example.com"] if notified else [])


def test_verify_bad_token_is_422(
    build_app: Callable[..., FastAPI], smtp: FakeSmtp
) -> None:
    client = TestClient(_verifying_app(build_app))

    res = client.post("/auth/verify", json={"token": "nope", "password": GOOD_PASSWORD})

    assert res.status_code == 422
    assert res.json()["code"] == "verification_token_invalid"


def test_verify_with_another_password_is_422_and_keeps_the_signup(
    build_app: Callable[..., FastAPI], smtp: FakeSmtp
) -> None:
    client = TestClient(_verifying_app(build_app))
    client.post("/auth/register", json=_SIGNUP)
    token = smtp.deliver_token()

    res = client.post(
        "/auth/verify", json={"token": token, "password": "not-the-password"}
    )

    assert res.status_code == 422
    assert res.json()["code"] == "signup_password_mismatch"
    ok = client.post("/auth/verify", json={"token": token, "password": GOOD_PASSWORD})
    assert ok.status_code == 200


def test_verify_token_is_single_use(
    build_app: Callable[..., FastAPI], smtp: FakeSmtp
) -> None:
    client = TestClient(_verifying_app(build_app))
    client.post("/auth/register", json=_SIGNUP)
    token = smtp.deliver_token()

    assert (
        client.post(
            "/auth/verify", json={"token": token, "password": GOOD_PASSWORD}
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/auth/verify", json={"token": token, "password": GOOD_PASSWORD}
        ).status_code
        == 422
    )


def test_register_with_verification_case_variant_is_409(
    build_app: Callable[..., FastAPI], smtp: FakeSmtp
) -> None:
    client = TestClient(_verifying_app(build_app))
    seed_user(username="NewBie", email="other@example.com", password=GOOD_PASSWORD)

    assert client.post("/auth/register", json=_SIGNUP).status_code == 409


def test_verify_conflicts_with_a_case_variant_created_since(
    build_app: Callable[..., FastAPI], smtp: FakeSmtp
) -> None:
    client = TestClient(_verifying_app(build_app))
    client.post("/auth/register", json=_SIGNUP)
    seed_user(username="NEWBIE", email="else@example.com", password=GOOD_PASSWORD)

    res = client.post(
        "/auth/verify", json={"token": smtp.deliver_token(), "password": GOOD_PASSWORD}
    )

    assert res.status_code == 409
    assert res.json()["code"] == "signup_conflict"


def test_verify_conflict_is_409(
    build_app: Callable[..., FastAPI], smtp: FakeSmtp
) -> None:
    client = TestClient(_verifying_app(build_app))
    client.post("/auth/register", json=_SIGNUP)
    seed_user(username="newbie", email="else@example.com", password=GOOD_PASSWORD)

    res = client.post(
        "/auth/verify", json={"token": smtp.deliver_token(), "password": GOOD_PASSWORD}
    )

    assert res.status_code == 409
    assert res.json()["code"] == "signup_conflict"


def test_resend_answers_the_same_for_known_and_unknown_emails(
    build_app: Callable[..., FastAPI], smtp: FakeSmtp
) -> None:
    client = TestClient(_verifying_app(build_app))
    client.post("/auth/register", json=_SIGNUP)
    first = smtp.deliver_token()

    known = client.post("/auth/verify/resend", json={"email": "N@example.com"})
    unknown = client.post("/auth/verify/resend", json={"email": "who@example.com"})

    assert known.status_code == unknown.status_code == 202
    assert known.json() == unknown.json()
    second = smtp.deliver_token()
    assert [m["To"] for m in smtp.sent] == ["n@example.com"] * 2
    assert second != first
    assert (
        client.post(
            "/auth/verify", json={"token": first, "password": GOOD_PASSWORD}
        ).status_code
        == 422
    )
    fresh = client.post(
        "/auth/verify", json={"token": second, "password": GOOD_PASSWORD}
    )
    assert fresh.status_code == 200
    assert fresh.json() == {"status": "pending"}


def test_verify_and_resend_are_403_when_registration_is_disabled(
    build_app: Callable[..., FastAPI],
) -> None:
    client = TestClient(build_app(auth={"registration_enabled": False}))

    assert (
        client.post(
            "/auth/verify", json={"token": "x", "password": GOOD_PASSWORD}
        ).status_code
        == 403
    )
    assert (
        client.post("/auth/verify/resend", json={"email": "a@example.com"}).status_code
        == 403
    )


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/auth/register", _SIGNUP),
        ("/auth/verify", {"token": "x", "password": GOOD_PASSWORD}),
        ("/auth/verify/resend", {"email": "a@example.com"}),
    ],
)
def test_verification_routes_are_rate_limited(
    build_app: Callable[..., FastAPI], smtp: FakeSmtp, path: str, body: dict
) -> None:
    app = _verifying_app(build_app, infra={"ratelimit_login": "2/minute"})
    app.state.rate_limiter = build_rate_limiter(
        settings_module.settings.infra, storage=MemoryStorage()
    )
    client = TestClient(app)

    codes = [client.post(path, json=body).status_code for _ in range(3)]

    assert codes[-1] == 429, codes


# --- login ------------------------------------------------------------------


def test_login_by_username(build_app: Callable[..., FastAPI]) -> None:
    app = build_app()
    seed_user(username="alice", email="alice@example.com", password=GOOD_PASSWORD)

    res = TestClient(app).post(
        "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
    )

    assert res.status_code == 200
    assert res.json()["username"] == "alice"
    assert SESSION_COOKIE_NAME in res.cookies


def test_login_sets_a_session_cookie_without_max_age(
    build_app: Callable[..., FastAPI],
) -> None:
    """No Max-Age/Expires: it is a session cookie, Redis TTL is the authority."""
    app = build_app()
    seed_user(username="alice", email="alice@example.com", password=GOOD_PASSWORD)

    res = TestClient(app).post(
        "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
    )

    assert res.status_code == 200
    set_cookie = res.headers["set-cookie"].lower()
    assert SESSION_COOKIE_NAME.lower() in set_cookie
    assert "max-age" not in set_cookie
    assert "expires" not in set_cookie


def test_login_by_mixed_case_email(build_app: Callable[..., FastAPI]) -> None:
    app = build_app()
    seed_user(username="alice", email="alice@example.com", password=GOOD_PASSWORD)

    res = TestClient(app).post(
        "/auth/login",
        json={"identifier": "Alice@Example.COM", "password": GOOD_PASSWORD},
    )

    assert res.status_code == 200
    assert res.json()["username"] == "alice"


def test_login_by_username_in_any_case(build_app: Callable[..., FastAPI]) -> None:
    app = build_app()
    seed_user(username="Alice", email="alice@example.com", password=GOOD_PASSWORD)
    client = TestClient(app)

    for identifier in ("alice", "ALICE"):
        res = client.post(
            "/auth/login", json={"identifier": identifier, "password": GOOD_PASSWORD}
        )
        assert res.status_code == 200, identifier
        assert res.json()["username"] == "Alice"


def test_login_strips_surrounding_whitespace(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app()
    seed_user(username="alice", email="alice@example.com", password=GOOD_PASSWORD)
    client = TestClient(app)

    for identifier in (" alice ", " alice@example.com\t"):
        res = client.post(
            "/auth/login", json={"identifier": identifier, "password": GOOD_PASSWORD}
        )
        assert res.status_code == 200, identifier
        assert res.json()["username"] == "alice"


def test_login_by_email(build_app: Callable[..., FastAPI]) -> None:
    app = build_app()
    seed_user(username="alice", email="alice@example.com", password=GOOD_PASSWORD)

    res = TestClient(app).post(
        "/auth/login",
        json={"identifier": "alice@example.com", "password": GOOD_PASSWORD},
    )

    assert res.status_code == 200
    assert res.json()["username"] == "alice"


def test_wrong_password_and_missing_user_are_identical_401(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app()
    seed_user(username="alice", email="alice@example.com", password=GOOD_PASSWORD)
    client = TestClient(app)

    wrong_pw = client.post(
        "/auth/login", json={"identifier": "alice", "password": "not-the-one"}
    )
    missing = client.post(
        "/auth/login", json={"identifier": "ghost", "password": GOOD_PASSWORD}
    )

    assert wrong_pw.status_code == 401
    assert missing.status_code == 401
    # Same body shape and content, so a probe cannot tell the two apart.
    assert wrong_pw.json() == missing.json()


def test_pending_user_with_correct_creds_is_403_pending(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app()
    seed_user(
        username="waiter",
        status=UserStatus.PENDING,
        email="w@example.com",
        password=GOOD_PASSWORD,
    )

    res = TestClient(app).post(
        "/auth/login", json={"identifier": "waiter", "password": GOOD_PASSWORD}
    )

    assert res.status_code == 403
    assert res.json() == {
        "detail": "Your account is pending approval",
        "code": "account_pending",
    }


def test_pending_user_with_wrong_creds_is_401(
    build_app: Callable[..., FastAPI],
) -> None:
    """Wrong credentials never reveal that the account is merely pending."""
    app = build_app()
    seed_user(
        username="waiter",
        status=UserStatus.PENDING,
        email="w@example.com",
        password=GOOD_PASSWORD,
    )

    res = TestClient(app).post(
        "/auth/login", json={"identifier": "waiter", "password": "nope"}
    )

    assert res.status_code == 401


def test_disabled_user_with_correct_creds_is_403_disabled(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app()
    seed_user(
        username="outcast",
        status=UserStatus.DISABLED,
        email="o@example.com",
        password=GOOD_PASSWORD,
    )

    res = TestClient(app).post(
        "/auth/login", json={"identifier": "outcast", "password": GOOD_PASSWORD}
    )

    assert res.status_code == 403
    assert res.json() == {
        "detail": "Your account is disabled",
        "code": "account_disabled",
    }


def test_disabled_user_with_wrong_creds_is_401(
    build_app: Callable[..., FastAPI],
) -> None:
    """Wrong credentials never reveal that the account is disabled."""
    app = build_app()
    seed_user(
        username="outcast",
        status=UserStatus.DISABLED,
        email="o@example.com",
        password=GOOD_PASSWORD,
    )

    res = TestClient(app).post(
        "/auth/login", json={"identifier": "outcast", "password": "nope"}
    )

    assert res.status_code == 401


# --- logout -----------------------------------------------------------------


def test_logout_clears_the_session(build_app: Callable[..., FastAPI]) -> None:
    app = build_app()
    seed_user(username="alice", email="alice@example.com", password=GOOD_PASSWORD)

    with TestClient(app) as client:
        client.post(
            "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
        )
        assert client.get("/auth/me").status_code == 200

        logout = client.post("/auth/logout")
        assert logout.status_code == 204

        assert client.get("/auth/me").status_code == 401


def test_get_logout_is_405(build_app: Callable[..., FastAPI]) -> None:
    app = build_app()

    res = TestClient(app).get("/auth/logout")

    assert res.status_code == 405


# --- me ---------------------------------------------------------------------


def test_me_without_a_session_is_401(build_app: Callable[..., FastAPI]) -> None:
    app = build_app()

    res = TestClient(app).get("/auth/me")

    assert res.status_code == 401


def test_me_without_a_session_says_authentication_required(
    build_app: Callable[..., FastAPI],
) -> None:
    res = TestClient(build_app()).get("/auth/me")

    assert res.json() == {"detail": "Authentication required"}


def test_me_for_a_session_whose_user_was_disabled_since_is_403(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app()
    user_id = seed_user(
        username="alice", email="alice@example.com", password=GOOD_PASSWORD
    )

    with TestClient(app) as client:
        client.post(
            "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
        )
        with new_session() as s:
            s.get(User, user_id).status = UserStatus.DISABLED
            s.commit()

        res = client.get("/auth/me")

    assert res.status_code == 403
    assert res.json()["code"] == "account_disabled"


def test_me_with_only_a_bearer_header_is_401(
    build_app: Callable[..., FastAPI],
) -> None:
    """Machine auth is gone, so a Bearer header alone resolves to anonymous."""
    app = build_app()

    res = TestClient(app).get(
        "/auth/me", headers={"Authorization": "Bearer some-random-token"}
    )

    assert res.status_code == 401


def test_a_bearer_header_does_not_displace_the_session_cookie(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app()
    with TestClient(app) as client:
        client.post(
            "/auth/setup",
            json={
                "username": "root",
                "email": "root@example.com",
                "password": GOOD_PASSWORD,
            },
        )

        res = client.get("/auth/me", headers={"Authorization": "Bearer junk"})

    assert res.status_code == 200
    assert res.json()["username"] == "root"


# --- password change --------------------------------------------------------


def test_password_change_happy_path(build_app: Callable[..., FastAPI]) -> None:
    app = build_app()
    seed_user(username="alice", email="alice@example.com", password=GOOD_PASSWORD)
    new_password = "brand-new-secret"

    with TestClient(app) as client:
        client.post(
            "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
        )
        changed = client.put(
            "/auth/password",
            json={"current_password": GOOD_PASSWORD, "new_password": new_password},
        )
        assert changed.status_code == 204
        client.post("/auth/logout")

        old = client.post(
            "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
        )
        assert old.status_code == 401
        new = client.post(
            "/auth/login", json={"identifier": "alice", "password": new_password}
        )
        assert new.status_code == 200


def test_password_change_keeps_current_session_revokes_others(
    build_app: Callable[..., FastAPI],
    fake_session_store,
) -> None:
    """The caller's own session survives; every other session for them stops."""
    app = build_app()
    user_id = seed_user(
        username="alice", email="alice@example.com", password=GOOD_PASSWORD
    )
    other_session = fake_session_store.create_session(user_id)

    with TestClient(app) as client:
        client.post(
            "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
        )
        assert client.get("/auth/me").status_code == 200

        changed = client.put(
            "/auth/password",
            json={
                "current_password": GOOD_PASSWORD,
                "new_password": "brand-new-secret",
            },
        )
        assert changed.status_code == 204

        # The session that made the change is still valid.
        assert client.get("/auth/me").status_code == 200

    # A different session for the same user was revoked.
    assert fake_session_store.get_user_id(other_session) is None


def test_password_change_wrong_current_is_403(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app()
    seed_user(username="alice", email="alice@example.com", password=GOOD_PASSWORD)

    with TestClient(app) as client:
        client.post(
            "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
        )
        res = client.put(
            "/auth/password",
            json={"current_password": "wrong", "new_password": "brand-new-secret"},
        )

    assert res.status_code == 403


def test_password_change_too_short_new_is_422(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app()
    seed_user(username="alice", email="alice@example.com", password=GOOD_PASSWORD)

    with TestClient(app) as client:
        client.post(
            "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
        )
        res = client.put(
            "/auth/password",
            json={"current_password": GOOD_PASSWORD, "new_password": "short"},
        )

    assert res.status_code == 422


def test_password_change_unauthenticated_is_401(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app()

    res = TestClient(app).put(
        "/auth/password",
        json={"current_password": GOOD_PASSWORD, "new_password": "brand-new-secret"},
    )

    assert res.status_code == 401


# --- /version.auth capabilities ---------------------------------------------


def test_version_auth_disabled_is_all_false(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app(mode="local")

    res = TestClient(app).get("/version/")

    assert res.status_code == 200
    auth = res.json()["auth"]
    assert auth == {
        "enabled": False,
        "registration_enabled": False,
        "registration_approval": False,
        "registration_verify_email": False,
        "setup_required": False,
        "password_login_enabled": True,
        "oidc_enabled": False,
        "oidc_provider_name": None,
    }


def test_version_setup_required_when_enabled_and_empty(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app(
        mode="server",
        auth={"registration_enabled": True, "registration_verify_email": False},
    )

    res = TestClient(app).get("/version/")

    auth = res.json()["auth"]
    assert auth["enabled"] is True
    assert auth["registration_enabled"] is True
    assert auth["setup_required"] is True


def test_version_setup_not_required_once_a_user_exists(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app(mode="server")
    seed_user(username="alice", email="alice@example.com", password=GOOD_PASSWORD)

    res = TestClient(app).get("/version/")

    auth = res.json()["auth"]
    assert auth["enabled"] is True
    assert auth["setup_required"] is False


def test_version_reports_registration_approval(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app(
        mode="server",
        auth={
            "registration_enabled": True,
            "registration_verify_email": False,
            "registration_approval": True,
        },
    )

    res = TestClient(app).get("/version/")

    assert res.json()["auth"]["registration_approval"] is True


def test_version_reports_no_registration_approval_when_disabled(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app(
        mode="server",
        auth={
            "registration_enabled": True,
            "registration_verify_email": False,
            "registration_approval": False,
        },
    )

    res = TestClient(app).get("/version/")

    assert res.json()["auth"]["registration_approval"] is False


def test_version_reports_registration_verify_email(
    build_app: Callable[..., FastAPI],
) -> None:
    on = build_app(
        mode="server", auth={"registration_enabled": True, "smtp_host": "mail.example"}
    )
    assert TestClient(on).get("/version/").json()["auth"]["registration_verify_email"]

    off = build_app(
        mode="server",
        auth={"registration_enabled": True, "registration_verify_email": False},
    )
    auth = TestClient(off).get("/version/").json()["auth"]
    assert auth["registration_verify_email"] is False


def test_version_advertises_oidc_when_configured(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app(
        auth={
            "oidc_issuer_url": "https://issuer.example",
            "oidc_client_id": "client",
            "oidc_client_secret": "secret",
            "oidc_provider_name": "Acme SSO",
        }
    )

    res = TestClient(app).get("/version/")

    auth = res.json()["auth"]
    assert auth["oidc_enabled"] is True
    assert auth["oidc_provider_name"] == "Acme SSO"


def test_version_oidc_provider_name_is_none_when_oidc_off(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app()

    res = TestClient(app).get("/version/")

    auth = res.json()["auth"]
    assert auth["oidc_enabled"] is False
    assert auth["oidc_provider_name"] is None


def test_password_login_disabled_under_oidc_only(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app(**merged(_OIDC, {"auth": {"oidc_only": True}}))

    res = TestClient(app).get("/version/")

    assert res.json()["auth"]["password_login_enabled"] is False


def test_password_login_reenabled_by_turning_oidc_only_off(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app(**merged(_OIDC, {"auth": {"oidc_only": True}}))
    settings_override(auth={"oidc_only": False})

    res = TestClient(app).get("/version/")

    assert res.json()["auth"]["password_login_enabled"] is True


def test_written_oidc_only_refuses_password_routes_and_false_restores(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app(**_OIDC)
    client = TestClient(app)
    login = {"identifier": "nobody", "password": GOOD_PASSWORD}

    with new_session() as db:
        runtime_settings.write(db, {"auth.oidc_only": True}, actor="test")
    assert client.get("/version/").json()["auth"]["password_login_enabled"] is False
    assert client.post("/auth/login", json=login).status_code == 403

    with new_session() as db:
        runtime_settings.write(db, {"auth.oidc_only": False}, actor="test")
    assert client.get("/version/").json()["auth"]["password_login_enabled"] is True
    assert client.post("/auth/login", json=login).status_code != 403


def test_setup_not_required_under_oidc_only_with_no_users(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app(**merged(_OIDC, {"auth": {"oidc_only": True}}))

    res = TestClient(app).get("/version/")

    auth = res.json()["auth"]
    assert auth["password_login_enabled"] is False
    assert auth["setup_required"] is False


def test_setup_403s_under_oidc_only(build_app: Callable[..., FastAPI]) -> None:
    app = build_app(**merged(_OIDC, {"auth": {"oidc_only": True}}))

    res = TestClient(app).post(
        "/auth/setup",
        json={
            "username": "root",
            "email": "root@example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 403
    assert res.json()["detail"] == "Password login is disabled"


def test_register_403s_under_oidc_only(build_app: Callable[..., FastAPI]) -> None:
    app = build_app(
        **merged(
            _OIDC,
            {
                "auth": {
                    "oidc_only": True,
                    "registration_enabled": True,
                    "registration_verify_email": False,
                }
            },
        )
    )

    res = TestClient(app).post(
        "/auth/register",
        json={
            "username": "newbie",
            "email": "n@example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 403


def test_login_403s_under_oidc_only(build_app: Callable[..., FastAPI]) -> None:
    app = build_app(**merged(_OIDC, {"auth": {"oidc_only": True}}))
    seed_user(username="alice", email="alice@example.com", password=GOOD_PASSWORD)

    res = TestClient(app).post(
        "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
    )

    assert res.status_code == 403


def test_password_change_403s_under_oidc_only(
    build_app: Callable[..., FastAPI],
) -> None:
    """Password login enabled at login time, then turned off before the change."""
    app = build_app(**merged(_OIDC, {"auth": {"oidc_only": True}}))
    settings_override(auth={"oidc_only": False})
    seed_user(username="alice", email="alice@example.com", password=GOOD_PASSWORD)

    with TestClient(app) as client:
        client.post(
            "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
        )
        settings_override(auth={"oidc_only": True})
        res = client.put(
            "/auth/password",
            json={
                "current_password": GOOD_PASSWORD,
                "new_password": "brand-new-secret",
            },
        )

    assert res.status_code == 403


def test_override_reenables_the_password_routes(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app(**merged(_OIDC, {"auth": {"oidc_only": True}}))
    settings_override(auth={"oidc_only": False})

    res = TestClient(app).post(
        "/auth/setup",
        json={
            "username": "root",
            "email": "root@example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 201


def test_logout_and_me_untouched_under_oidc_only(
    build_app: Callable[..., FastAPI],
) -> None:
    """Logout and /me stay reachable even though password login is off."""
    app = build_app(**merged(_OIDC, {"auth": {"oidc_only": True}}))
    settings_override(auth={"oidc_only": False})
    seed_user(username="alice", email="alice@example.com", password=GOOD_PASSWORD)

    with TestClient(app) as client:
        login = client.post(
            "/auth/login", json={"identifier": "alice", "password": GOOD_PASSWORD}
        )
        assert login.status_code == 200

        settings_override(auth={"oidc_only": True})

        assert client.get("/auth/me").status_code == 200
        assert client.post("/auth/logout").status_code == 204
        assert client.get("/auth/me").status_code == 401


def test_admin_bot_management_route_is_gone(
    build_app: Callable[..., FastAPI],
    fake_session_store,
) -> None:
    """Machine auth is gone, so no admin routes for it exist to reach."""
    app = build_app()
    app.include_router(admin_router, prefix="/admin")
    admin_id = seed_user(
        username="admin",
        role=UserRole.ADMIN,
        email="admin@example.com",
        password=GOOD_PASSWORD,
    )
    session_id = fake_session_store.create_session(admin_id)

    res = TestClient(app, cookies={SESSION_COOKIE_NAME: session_id}).get(
        "/admin/service-accounts"
    )

    assert res.status_code == 404


# --- router mounting (main.py wiring) ---------------------------------------


def _paths(app: FastAPI) -> set[str]:
    return set(app.openapi()["paths"])


def test_auth_router_is_absent_when_auth_disabled() -> None:
    app = create_app(Settings(), worker_factory=IdleWorker)

    assert not any(p.startswith(f"{API_V1_PREFIX}/auth/setup") for p in _paths(app))
