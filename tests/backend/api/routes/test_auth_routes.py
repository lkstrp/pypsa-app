"""The public auth API: setup, register, login, logout, me, password change.

Exercised end-to-end through a TestClient so the session cookie set on one
response actually authenticates the next request.
"""

import threading
import time
from collections.abc import Callable
from types import SimpleNamespace

import httpx
import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI
from fastapi.testclient import TestClient
from limits.aio.storage import MemoryStorage
from limits.aio.storage import memory as limits_memory
from limits.errors import StorageError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.api.error_handlers import install_exception_handlers
from pypsa_app.backend.api.ratelimit import build_rate_limiter
from pypsa_app.backend.api.routes.auth import router as auth_router
from pypsa_app.backend.api.routes.project_members import router as members_router
from pypsa_app.backend.api.routes.version import router as version_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import ConflictError
from pypsa_app.backend.filehost.listener import configured_origin
from pypsa_app.backend.models import PendingSignup, User, UserRole, UserStatus
from pypsa_app.backend.schemas.auth import SetupRequest
from pypsa_app.backend.services.accounts import auth as auth_service
from pypsa_app.backend.settings import SESSION_COOKIE_NAME
from tests.support.mail import FakeSmtp
from tests.support.races import meet_at_the_flush
from tests.support.schema import install_schema
from tests.support.settings import merged, settings_override
from tests.support.sign_ins import is_signed_in, sign_in
from tests.support.users import GOOD_PASSWORD, add_project, seed_user

_LOGIN = {"identifier": "alice", "password": GOOD_PASSWORD}


@pytest.fixture
def build_app(tmp_path) -> Callable[..., FastAPI]:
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
        install_schema()

        app = FastAPI()
        # /version reads the origin create_app seeds.
        app.state.file_host_origin = configured_origin(settings)
        install_exception_handlers(app)
        app.include_router(auth_router, prefix="/auth")
        app.include_router(version_router, prefix="/version")
        return app

    return _make


# --- setup ------------------------------------------------------------------


def test_setup_creates_the_first_admin_and_signs_it_in(
    build_app: Callable[..., FastAPI],
) -> None:
    """The username is trimmed and the email lowercased on the way in."""
    client = TestClient(build_app())

    res = client.post(
        "/auth/setup",
        json={
            "username": "  root  ",
            "email": "Root@Example.com",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 201
    body = res.json()
    assert body["username"] == "root"
    assert body["email"] == "root@example.com"
    assert body["role"] == "admin"
    assert "password_hash" not in body
    assert SESSION_COOKIE_NAME in res.cookies
    me = client.get("/auth/me")
    assert me.status_code == 200
    assert me.json() == body


_SETUP_BODY = {
    "username": "root",
    "email": "root@example.com",
    "password": GOOD_PASSWORD,
}


def test_setup_conflicts_for_a_signed_in_caller(
    build_app: Callable[..., FastAPI],
) -> None:
    """A session does not get its holder past the closed setup."""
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


def test_setup_conflicts_once_a_user_with_a_password_exists(
    build_app: Callable[..., FastAPI],
) -> None:
    """Any password closes setup, a member's included."""
    app = build_app()
    seed_user(username="member", password=GOOD_PASSWORD)

    with TestClient(app) as client:
        version = client.get("/version/")
        assert version.json()["auth"]["setup_required"] is False

        res = client.post("/auth/setup", json=_SETUP_BODY)

    assert res.status_code == 409


def test_concurrent_setups_create_one_admin(db: Session) -> None:
    """Two setups racing past the eligibility check leave a single admin."""
    barrier = threading.Barrier(2)
    outcomes: list[object] = []

    def _setup(name: str) -> None:
        body = SetupRequest(
            username=name, email=f"{name}@example.com", password=GOOD_PASSWORD
        )
        with new_session() as s:
            # Without the setup lock both threads get there before either commits.
            meet_at_the_flush(s, barrier)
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


def test_a_bad_name_or_a_short_password_is_422_on_every_route(
    build_app: Callable[..., FastAPI],
) -> None:
    client = TestClient(
        build_app(
            auth={"registration_enabled": True, "registration_verify_email": False}
        )
    )
    names = (
        "   ",
        "al ice",
        "al\tice",
        "al\nice",
        "al\x07ice",
        "al\u200bice",
        "al@ice",
        "J\u00f6rg",
        "\u0430lice",
        "al/ice",
        "al:ice",
        "x" * 65,
    )
    short = "x" * 14
    requests = [
        *(
            ("POST", path, {**_SETUP_BODY, **wrong})
            for path in ("/auth/setup", "/auth/register")
            for wrong in (*({"username": n} for n in names), {"password": short})
        ),
        (
            "PUT",
            "/auth/password",
            {"current_password": GOOD_PASSWORD, "new_password": short},
        ),
    ]

    accepted = [
        (path, body)
        for method, path, body in requests
        if client.request(method, path, json=body).status_code != 422
    ]

    assert accepted == []
    with new_session() as s:
        assert s.scalar(select(func.count()).select_from(User)) == 0


def test_setup_and_register_take_any_password_of_15_characters(
    build_app: Callable[..., FastAPI],
) -> None:
    client = TestClient(
        build_app(
            auth={"registration_enabled": True, "registration_verify_email": False}
        )
    )
    password = "x" * 15

    setup = client.post("/auth/setup", json={**_SETUP_BODY, "password": password})
    register = client.post(
        "/auth/register",
        json={"username": "ada", "email": "ada@example.com", "password": password},
    )

    assert setup.status_code == 201
    assert register.status_code == 201


# --- register ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("approval", "outcome"), [(True, "pending"), (False, "active")]
)
def test_register_reports_the_outcome_and_signs_nobody_in(
    build_app: Callable[..., FastAPI], *, approval: bool, outcome: str
) -> None:
    app = build_app(
        auth={
            "registration_enabled": True,
            "registration_verify_email": False,
            "registration_approval": approval,
        }
    )
    seed_user(username="first", password=GOOD_PASSWORD)

    res = TestClient(app).post("/auth/register", json=_SETUP_BODY)

    assert res.status_code == 201
    assert res.json() == {"outcome": outcome}
    assert SESSION_COOKIE_NAME not in res.cookies


def test_register_trims_the_name_and_lowercases_the_email(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app(
        auth={"registration_enabled": True, "registration_verify_email": False}
    )
    seed_user(username="first", password=GOOD_PASSWORD)

    res = TestClient(app).post(
        "/auth/register",
        json={
            "username": " Alice ",
            "email": "Alice@X.org",
            "password": GOOD_PASSWORD,
        },
    )

    assert res.status_code == 201
    with new_session() as s:
        rows = s.execute(
            select(User.username, User.email).where(User.username != "first")
        ).all()
    assert rows == [("Alice", "alice@x.org")]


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
    seed_user(username="first", password=GOOD_PASSWORD)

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


def _signup_body(username: str, password: str) -> dict[str, str]:
    return {"username": username, "email": "n@example.com", "password": password}


def _user_rows() -> list[tuple[object, ...]]:
    with new_session() as s:
        return [tuple(row) for row in s.execute(select(User.__table__))]


def test_register_with_verification_is_202_and_sends_a_link(
    build_app: Callable[..., FastAPI], smtp: FakeSmtp
) -> None:
    client = TestClient(_verifying_app(build_app))
    seed_user(username="first", password=GOOD_PASSWORD)

    res = client.post("/auth/register", json=_SIGNUP)

    assert res.status_code == 202
    assert res.json() == {"outcome": "verify_email"}
    assert smtp.sent == []
    smtp.drain()
    (mail,) = smtp.sent
    assert mail["To"] == "n@example.com"
    assert "newbie" not in mail.get_body(preferencelist=("plain",)).get_content()
    assert smtp.token()
    with new_session() as s:
        assert s.scalar(select(User).where(User.username == "newbie")) is None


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
    if status == "active":
        assert client.get("/auth/me").json()["username"] == "newbie"
    else:
        assert SESSION_COOKIE_NAME not in res.cookies
        assert client.get("/auth/me").status_code == 401
    smtp.drain()
    assert [m["To"] for m in smtp.sent] == (["boss@example.com"] if notified else [])
    for mail in smtp.sent:
        assert "newbie" in mail.get_body(preferencelist=("plain",)).get_content()


def test_verify_bad_token_is_422(
    build_app: Callable[..., FastAPI], smtp: FakeSmtp
) -> None:
    client = TestClient(_verifying_app(build_app))
    seed_user(username="first", password=GOOD_PASSWORD)

    res = client.post("/auth/verify", json={"token": "nope", "password": GOOD_PASSWORD})

    assert res.status_code == 422
    assert res.json()["code"] == "verification_token_invalid"


def test_verify_with_another_password_is_422_and_keeps_the_signup(
    build_app: Callable[..., FastAPI], smtp: FakeSmtp
) -> None:
    client = TestClient(_verifying_app(build_app))
    seed_user(username="first", password=GOOD_PASSWORD)
    client.post("/auth/register", json=_SIGNUP)
    token = smtp.deliver_token()

    res = client.post(
        "/auth/verify", json={"token": token, "password": "not-the-password"}
    )

    assert res.status_code == 422
    assert res.json()["code"] == "signup_password_mismatch"
    ok = client.post("/auth/verify", json={"token": token, "password": GOOD_PASSWORD})
    assert ok.status_code == 200


def test_verify_conflicts_with_a_case_variant_created_since(
    build_app: Callable[..., FastAPI], smtp: FakeSmtp
) -> None:
    client = TestClient(_verifying_app(build_app))
    seed_user(username="first", password=GOOD_PASSWORD)
    client.post("/auth/register", json=_SIGNUP)
    seed_user(username="NEWBIE", email="else@example.com", password=GOOD_PASSWORD)

    res = client.post(
        "/auth/verify", json={"token": smtp.deliver_token(), "password": GOOD_PASSWORD}
    )

    assert res.status_code == 409
    assert res.json()["code"] == "signup_conflict"


@pytest.mark.parametrize("link", [0, 1], ids=["first-link", "second-link"])
@pytest.mark.parametrize("own", [0, 1], ids=["first-signup", "second-signup"])
def test_two_sign_ups_of_one_address_each_finish_through_either_link(
    build_app: Callable[..., FastAPI], smtp: FakeSmtp, link: int, own: int
) -> None:
    client = TestClient(
        _verifying_app(build_app, auth={"registration_approval": False})
    )
    seed_user(username="admin", password=GOOD_PASSWORD)
    signups = [("first", "password-of-the-first"), ("second", "password-of-the-second")]
    links = []
    for name, password in signups:
        res = client.post("/auth/register", json=_signup_body(name, password))
        assert res.status_code == 202
        links.append(smtp.deliver_token())
    name, password = signups[own]

    res = client.post("/auth/verify", json={"token": links[link], "password": password})

    assert res.status_code == 200
    assert client.get("/auth/me").json()["username"] == name


@pytest.mark.parametrize("has_account", [False, True], ids=["free", "with-account"])
def test_register_answers_alike_below_and_above_the_mail_limit(
    build_app: Callable[..., FastAPI],
    smtp: FakeSmtp,
    monkeypatch: pytest.MonkeyPatch,
    *,
    has_account: bool,
) -> None:
    client = TestClient(_verifying_app(build_app))
    seed_user(username="first", password=GOOD_PASSWORD)
    if has_account:
        seed_user(username="owner", email="n@example.com", password=GOOD_PASSWORD)
    hashed: list[str] = []
    real_hash = PasswordHasher.hash

    def _counting(hasher: PasswordHasher, password: str) -> str:
        hashed.append(password)
        return real_hash(hasher, password)

    # At the library, so every argon2 hash of the request counts.
    monkeypatch.setattr(PasswordHasher, "hash", _counting)
    users = _user_rows()

    for _ in range(5):
        hashed.clear()
        res = client.post("/auth/register", json=_SIGNUP)

        assert (res.status_code, res.json()) == (202, {"outcome": "verify_email"})
        assert hashed == [GOOD_PASSWORD]
        assert _user_rows() == users
    smtp.drain()
    assert len(smtp.sent) == 3


def test_sign_up_by_mail_from_start_to_finish(
    build_app: Callable[..., FastAPI], smtp: FakeSmtp
) -> None:
    app = _verifying_app(build_app, auth={"registration_approval": False})
    app.include_router(members_router, prefix="/projects")
    seed_user(username="admin", password=GOOD_PASSWORD)
    owner, stranger = "password-of-the-owner", "password-of-the-stranger"
    visitor = TestClient(app)

    links, mails = [], []
    for name, password in (("ada", owner), ("evil.example.com", stranger)):
        res = visitor.post("/auth/register", json=_signup_body(name, password))
        assert res.status_code == 202
        links.append(smtp.deliver_token())
        (mail,) = smtp.sent[len(mails) :]
        mails.append(mail)

    texts = []
    for mail, token in zip(mails, links, strict=True):
        parts = [mail["Subject"], mail["To"]]
        parts += [
            mail.get_body(preferencelist=(kind,)).get_content()
            for kind in ("plain", "html")
        ]
        text = "\n".join(parts)
        assert token in text
        text = text.replace(token, "<token>")
        assert "ada" not in text
        assert "evil.example.com" not in text
        texts.append(text)
    assert texts[0] == texts[1]

    res = visitor.post("/auth/verify", json={"token": links[1], "password": owner})
    assert res.status_code == 200
    assert res.json() == {"status": "active"}
    assert visitor.get("/auth/me").json()["username"] == "ada"

    res = visitor.post("/auth/verify", json={"token": links[0], "password": stranger})
    assert res.status_code == 422
    assert res.json()["code"] == "verification_token_invalid"

    boss = seed_user(username="boss", password=GOOD_PASSWORD)
    with new_session() as s:
        project_id = add_project(s, s.get_one(User, boss)).id
    project_owner = TestClient(app)
    login = {"identifier": "boss", "password": GOOD_PASSWORD}
    assert project_owner.post("/auth/login", json=login).status_code == 200
    found = project_owner.get(
        f"/projects/{project_id}/members/lookup", params={"q": "n@example.com"}
    )
    assert found.json()["user"]["username"] == "ada"

    smtp.sent.clear()
    answers = []
    for sent in (1, 0):
        res = visitor.post("/auth/register", json=_signup_body("late", stranger))
        answers.append((res.status_code, res.json()))
        before = len(smtp.sent)
        smtp.drain()
        assert len(smtp.sent) - before == sent
    assert answers == [(202, {"outcome": "verify_email"})] * 2
    assert "token=" not in smtp.sent[0].get_body(("plain",)).get_content()


def test_signing_up_is_403_when_registration_is_disabled(
    build_app: Callable[..., FastAPI],
) -> None:
    client = TestClient(build_app(auth={"registration_enabled": False}))

    codes = {
        path: client.post(path, json=body).status_code
        for path, body in {
            "/auth/register": _SIGNUP,
            "/auth/verify": {"token": "x", "password": GOOD_PASSWORD},
        }.items()
    }

    assert set(codes.values()) == {403}, codes


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/auth/register", _SIGNUP),
        ("/auth/verify", {"token": "x", "password": GOOD_PASSWORD}),
        ("/auth/forgot-password", {"email": "n@example.com"}),
        ("/auth/reset-password", {"token": "x", "password": GOOD_PASSWORD}),
    ],
)
def test_mail_routes_are_rate_limited(
    build_app: Callable[..., FastAPI], smtp: FakeSmtp, path: str, body: dict
) -> None:
    app = _verifying_app(build_app, infra={"ratelimit_login": "2/minute"})
    app.state.rate_limiter = build_rate_limiter(
        settings_module.settings.infra, storage=MemoryStorage()
    )
    client = TestClient(app)

    codes = [client.post(path, json=body).status_code for _ in range(3)]

    assert codes[-1] == 429, codes


# --- sign-up before the setup -------------------------------------------------

_NOT_SET_UP = {"detail": "This server is not set up yet"}


@pytest.mark.parametrize("system_user", [False, True], ids=["empty", "system-user"])
def test_register_is_refused_until_the_setup_is_done(
    build_app: Callable[..., FastAPI], *, system_user: bool
) -> None:
    """The passwordless admin left by local mode does not open sign-up."""
    app = build_app(
        auth={"registration_enabled": True, "registration_verify_email": False}
    )
    if system_user:
        seed_user(username="system", role=UserRole.ADMIN)
    client = TestClient(app)

    refused = client.post("/auth/register", json=_SIGNUP)

    assert refused.status_code == 409
    assert refused.json() == _NOT_SET_UP
    with new_session() as s:
        assert s.scalar(select(User).where(User.username == "newbie")) is None
    assert client.post("/auth/setup", json=_SETUP_BODY).status_code == 201
    assert client.post("/auth/register", json=_SIGNUP).status_code == 201


def test_register_with_verification_before_the_setup_writes_and_sends_nothing(
    build_app: Callable[..., FastAPI], smtp: FakeSmtp
) -> None:
    client = TestClient(_verifying_app(build_app))

    res = client.post("/auth/register", json=_SIGNUP)

    assert res.status_code == 409
    assert res.json() == _NOT_SET_UP
    with new_session() as s:
        assert s.scalar(select(func.count()).select_from(PendingSignup)) == 0
    smtp.drain()
    assert smtp.sent == []


def test_a_signup_link_opened_before_the_setup_works_after_it(
    build_app: Callable[..., FastAPI], smtp: FakeSmtp
) -> None:
    client = TestClient(_verifying_app(build_app))
    first = seed_user(username="first", password=GOOD_PASSWORD)
    client.post("/auth/register", json=_SIGNUP)
    body = {"token": smtp.deliver_token(), "password": GOOD_PASSWORD}
    with new_session() as s:
        s.delete(s.get_one(User, first))
        s.commit()

    refused = client.post("/auth/verify", json=body)

    assert refused.status_code == 409
    assert refused.json() == _NOT_SET_UP
    with new_session() as s:
        assert s.scalar(select(func.count()).select_from(PendingSignup)) == 1
    assert client.post("/auth/setup", json=_SETUP_BODY).status_code == 201
    assert client.post("/auth/verify", json=body).status_code == 200


# --- forgotten password -----------------------------------------------------


def test_every_address_gets_the_same_answer_and_only_an_eligible_one_a_mail(
    build_app: Callable[..., FastAPI], smtp: FakeSmtp
) -> None:
    client = TestClient(_verifying_app(build_app))
    accounts = {
        "waiting": (UserStatus.PENDING, True),
        "disabled": (UserStatus.DISABLED, True),
        "unconfirmed": (UserStatus.ACTIVE, False),
        "active": (UserStatus.ACTIVE, True),
    }
    for name, (status, confirmed) in accounts.items():
        seed_user(
            username=name,
            email=f"{name}@example.com",
            status=status,
            email_confirmed=confirmed,
        )

    answers = [
        client.post("/auth/forgot-password", json={"email": f"{name}@example.com"})
        for name in ["unknown", *accounts]
        for _ in range(4)
    ]

    assert {(a.status_code, a.content) for a in answers} == {(204, b"")}
    assert not any("set-cookie" in a.headers for a in answers)
    smtp.drain()
    assert [m["To"] for m in smtp.sent] == ["active@example.com"] * 3


def test_asking_without_a_mail_server_is_503(
    build_app: Callable[..., FastAPI],
) -> None:
    client = TestClient(build_app())

    res = client.post("/auth/forgot-password", json={"email": "n@example.com"})

    assert res.status_code == 503


def test_reset_a_forgotten_password_from_start_to_finish(
    build_app: Callable[..., FastAPI], smtp: FakeSmtp
) -> None:
    app = _verifying_app(build_app)
    seed_user(
        username="alice",
        email="alice@example.com",
        password=GOOD_PASSWORD,
        email_confirmed=True,
    )
    signed_in, visitor = TestClient(app), TestClient(app)
    assert signed_in.post("/auth/login", json=_LOGIN).status_code == 200
    links = []
    for _ in range(2):
        res = visitor.post("/auth/forgot-password", json={"email": "Alice@Example.com"})
        assert res.status_code == 204
        links.append(smtp.deliver_token())

    def _reset(token: str, password: str) -> httpx.Response:
        return visitor.post(
            "/auth/reset-password", json={"token": token, "password": password}
        )

    new_password = "chosen-through-the-mail"
    assert _reset(links[0], "x" * 14).status_code == 422
    assert signed_in.get("/auth/me").status_code == 200
    res = _reset(links[0], new_password)

    assert (res.status_code, res.content) == (204, b"")
    assert "set-cookie" not in res.headers
    assert signed_in.get("/auth/me").status_code == 401
    assert visitor.post("/auth/login", json=_LOGIN).status_code == 401
    late = _reset(links[1], "another-new-password")
    assert late.status_code == 422
    assert late.json()["code"] == "password_reset_token_invalid"
    login = _LOGIN | {"password": new_password}
    assert visitor.post("/auth/login", json=login).status_code == 200


# --- login ------------------------------------------------------------------


def test_login_takes_the_name_or_email_in_any_case_and_padding(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app()
    seed_user(username="Alice", email="Alice@example.com", password=GOOD_PASSWORD)

    for identifier in (
        "Alice",
        "alice",
        "ALICE",
        " alice ",
        "alice@example.com",
        "Alice@Example.COM",
        " alice@example.com\t",
    ):
        res = TestClient(app).post(
            "/auth/login", json={"identifier": identifier, "password": GOOD_PASSWORD}
        )
        assert res.status_code == 200, identifier
        assert res.json()["username"] == "Alice"
        assert res.json()["last_login"] is not None
        assert SESSION_COOKIE_NAME in res.cookies


def test_a_name_from_before_the_name_rule_still_signs_in(
    build_app: Callable[..., FastAPI],
) -> None:
    client = TestClient(build_app())
    seed_user(username="J\u00f6rg/Old:1", password=GOOD_PASSWORD)

    res = client.post(
        "/auth/login",
        json={"identifier": "J\u00f6rg/Old:1", "password": GOOD_PASSWORD},
    )

    assert res.status_code == 200, res.text
    assert client.get("/auth/me").json()["username"] == "J\u00f6rg/Old:1"


# --- logout -----------------------------------------------------------------


def test_get_logout_is_405(build_app: Callable[..., FastAPI]) -> None:
    app = build_app()

    res = TestClient(app).get("/auth/logout")

    assert res.status_code == 405


def test_logout_ends_the_session_and_clears_the_cookie(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app()
    seed_user(username="alice", email="alice@example.com", password=GOOD_PASSWORD)

    with TestClient(app) as client:
        assert client.post("/auth/login", json=_LOGIN).status_code == 200
        secret = client.cookies[SESSION_COOKIE_NAME]

        assert client.post("/auth/logout").status_code == 204
        assert not is_signed_in(secret)
        assert SESSION_COOKIE_NAME not in client.cookies
        assert client.get("/auth/me").status_code == 401


def test_an_https_deployment_ignores_the_unprefixed_session_cookie(
    build_app: Callable[..., FastAPI],
) -> None:
    """A sibling subdomain can plant `pypsa_session`, but no `__Host-` cookie."""
    base_url = "https://testserver"
    app = build_app(app={"base_url": base_url})
    victim = seed_user(
        username="victim", email="victim@example.com", password=GOOD_PASSWORD
    )
    attacker = seed_user(
        username="attacker", email="attacker@example.com", password=GOOD_PASSWORD
    )
    own = sign_in(victim)
    planted = sign_in(attacker)
    client = TestClient(app, base_url=base_url)

    alone = client.get("/auth/me", headers={"Cookie": f"pypsa_session={planted}"})
    both = client.get(
        "/auth/me",
        headers={"Cookie": f"__Host-pypsa_session={own}; pypsa_session={planted}"},
    )

    assert is_signed_in(planted)
    assert alone.status_code == 401
    assert both.json()["username"] == "victim"


# --- me ---------------------------------------------------------------------


def test_me_without_a_session_is_401(build_app: Callable[..., FastAPI]) -> None:
    app = build_app()

    res = TestClient(app).get("/auth/me")

    assert res.status_code == 401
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


def test_password_change_renews_this_cookie_and_ends_every_other_sign_in(
    build_app: Callable[..., FastAPI],
) -> None:
    """The caller goes on with a new cookie, a copy of the old one is dead."""
    app = build_app()
    user_id = seed_user(
        username="alice", email="alice@example.com", password=GOOD_PASSWORD
    )
    other = sign_in(user_id)
    new_password = "brand-new-secret"

    with TestClient(app) as client:
        client.post("/auth/login", json=_LOGIN)
        old_secret = client.cookies[SESSION_COOKIE_NAME]
        wrong = client.put(
            "/auth/password",
            json={"current_password": "wrong", "new_password": new_password},
        )
        assert wrong.status_code == 403
        assert is_signed_in(other)
        changed = client.put(
            "/auth/password",
            json={"current_password": GOOD_PASSWORD, "new_password": new_password},
        )
        assert changed.status_code == 204
        assert client.get("/auth/me").status_code == 200
        assert not is_signed_in(other)
        assert client.cookies[SESSION_COOKIE_NAME] != old_secret
        stolen = TestClient(app, cookies={SESSION_COOKIE_NAME: old_secret})
        assert stolen.get("/auth/me").status_code == 401

        client.post("/auth/logout")
        old = client.post("/auth/login", json=_LOGIN)
        new = client.post("/auth/login", json={**_LOGIN, "password": new_password})

    assert old.status_code == 401
    assert new.status_code == 200


def test_an_eight_character_password_still_signs_in_and_can_be_changed(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app()
    old_password, new_password = "x" * 8, "x" * 15
    seed_user(username="alice", email="alice@example.com", password=old_password)

    with TestClient(app) as client:
        old = client.post("/auth/login", json={**_LOGIN, "password": old_password})
        changed = client.put(
            "/auth/password",
            json={"current_password": old_password, "new_password": new_password},
        )
        new = client.post("/auth/login", json={**_LOGIN, "password": new_password})

    assert old.status_code == 200
    assert changed.status_code == 204
    assert new.status_code == 200


def test_password_change_unauthenticated_is_401(
    build_app: Callable[..., FastAPI],
) -> None:
    app = build_app()

    res = TestClient(app).put(
        "/auth/password",
        json={"current_password": GOOD_PASSWORD, "new_password": "brand-new-secret"},
    )

    assert res.status_code == 401


# --- wrong passwords per account --------------------------------------------


def _counting_app(
    build_app: Callable[..., FastAPI], storage: MemoryStorage | None = None
) -> FastAPI:
    """The auth routes with the rate limiter on and the address limit out of the way."""
    app = build_app(infra={"ratelimit_login": "1000/minute"})
    app.state.rate_limiter = build_rate_limiter(
        settings_module.settings.infra, storage=storage or MemoryStorage()
    )
    return app


def _set_clock(monkeypatch: pytest.MonkeyPatch, now: float) -> None:
    """Set the app's clock and the memory storage's own, which conftest pins."""
    monkeypatch.setattr(time, "time", lambda: now)
    monkeypatch.setattr(limits_memory, "time", SimpleNamespace(time=lambda: now))


def _login_from(
    app: FastAPI, address: str, identifier: str, password: str
) -> httpx.Response:
    return TestClient(app, client=(address, 50000)).post(
        "/auth/login", json={"identifier": identifier, "password": password}
    )


def _spend_login_count(app: FastAPI, identifier: str) -> None:
    codes = [
        _login_from(app, f"10.0.0.{n}", identifier, "wrong").status_code
        for n in range(10)
    ]
    assert codes == [401] * 10


@pytest.mark.parametrize("identifier", ["alice", "ghost"])
def test_the_eleventh_wrong_password_is_refused_from_any_address(
    build_app: Callable[..., FastAPI],
    monkeypatch: pytest.MonkeyPatch,
    identifier: str,
) -> None:
    """A name nobody has gives the same answers, so a refusal reveals no account."""
    app = _counting_app(build_app)
    seed_user(username="alice", password=GOOD_PASSWORD)
    _set_clock(monkeypatch, 1_800_000_000.0)
    _spend_login_count(app, identifier)
    _set_clock(monkeypatch, 1_800_000_060.0)

    refused = _login_from(app, "10.0.0.99", identifier, "wrong")

    assert refused.status_code == 429
    assert refused.headers["retry-after"] == "540"
    assert refused.json() == {
        "detail": "Too many wrong passwords. Try again in 540 seconds."
    }
    assert set(refused.headers) == {"retry-after", "content-length", "content-type"}


def test_the_right_password_waits_until_the_time_is_over(
    build_app: Callable[..., FastAPI], monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _counting_app(build_app)
    seed_user(username="alice", password=GOOD_PASSWORD)
    _set_clock(monkeypatch, 1_800_000_000.0)
    _spend_login_count(app, "alice")

    _set_clock(monkeypatch, 1_800_000_599.0)
    during = _login_from(app, "10.0.0.99", "alice", GOOD_PASSWORD)
    _set_clock(monkeypatch, 1_800_000_601.0)
    after = _login_from(app, "10.0.0.99", "alice", GOOD_PASSWORD)

    assert during.status_code == 429
    assert after.status_code == 200


def test_case_variants_of_a_name_share_the_count(
    build_app: Callable[..., FastAPI],
) -> None:
    app = _counting_app(build_app)
    for identifier in ("iris", "IRIS", "\u0130r\u0130s", " Iris ", "ir\u0130s") * 2:
        assert _login_from(app, "10.0.0.1", identifier, "wrong").status_code == 401

    assert _login_from(app, "10.0.0.1", "iris", "wrong").status_code == 429
    assert _login_from(app, "10.0.0.1", "irma", "wrong").status_code == 401


def test_right_passwords_neither_count_nor_reset_the_count(
    build_app: Callable[..., FastAPI],
) -> None:
    app = _counting_app(build_app)
    seed_user(username="alice", password=GOOD_PASSWORD)

    wrong = [_login_from(app, "10.0.0.1", "alice", "wrong") for _ in range(9)]
    right = [_login_from(app, "10.0.0.1", "alice", GOOD_PASSWORD) for _ in range(11)]
    last = [_login_from(app, "10.0.0.1", "alice", "wrong") for _ in range(2)]

    assert [r.status_code for r in wrong] == [401] * 9
    assert [r.status_code for r in right] == [200] * 11
    assert [r.status_code for r in last] == [401, 429]


def test_a_session_and_the_password_form_outlast_a_spent_login_count(
    build_app: Callable[..., FastAPI],
) -> None:
    app = _counting_app(build_app)
    seed_user(username="alice", email="alice@example.com", password=GOOD_PASSWORD)
    client = TestClient(app)
    assert client.post("/auth/login", json=_LOGIN).status_code == 200
    _spend_login_count(app, _LOGIN["identifier"])
    assert client.post("/auth/login", json=_LOGIN).status_code == 429

    assert client.get("/auth/me").status_code == 200
    changed = client.put(
        "/auth/password",
        json={"current_password": GOOD_PASSWORD, "new_password": "brand-new-secret"},
    )
    assert changed.status_code == 204


def test_the_password_form_refuses_after_ten_wrong_current_passwords(
    build_app: Callable[..., FastAPI],
) -> None:
    app = _counting_app(build_app)
    seed_user(username="alice", email="alice@example.com", password=GOOD_PASSWORD)
    client = TestClient(app)
    client.post("/auth/login", json=_LOGIN)

    def _change(current: str) -> httpx.Response:
        return client.put(
            "/auth/password",
            json={"current_password": current, "new_password": "brand-new-secret"},
        )

    assert [_change("wrong").status_code for _ in range(10)] == [403] * 10
    refused = _change(GOOD_PASSWORD)

    assert refused.status_code == 429
    assert refused.json()["detail"].startswith("Too many wrong passwords.")
    assert client.post("/auth/login", json=_LOGIN).status_code == 200


def test_a_failing_count_refuses_the_login_with_503(
    build_app: Callable[..., FastAPI],
) -> None:
    class _BrokenStorage(MemoryStorage):
        async def get_moving_window(
            self, *args: object, **kwargs: object
        ) -> tuple[float, int]:
            raise StorageError(RuntimeError("redis down"))

    app = _counting_app(build_app, _BrokenStorage())
    seed_user(username="alice", password=GOOD_PASSWORD)

    res = _login_from(app, "10.0.0.1", "alice", GOOD_PASSWORD)

    assert res.status_code == 503
    assert res.json()["detail"] == (
        "Rate limiting temporarily unavailable. Please try again."
    )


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
        "password_reset_by_mail": False,
        "setup_required": False,
    }


@pytest.mark.parametrize(
    ("auth", "seeded", "expected"),
    [
        (
            {"registration_enabled": True, "registration_verify_email": False},
            False,
            {
                "registration_enabled": True,
                "registration_approval": True,
                "registration_verify_email": False,
                "password_reset_by_mail": False,
                "setup_required": True,
            },
        ),
        (
            {
                "registration_enabled": True,
                "registration_approval": False,
                "smtp_host": "mail.example",
            },
            True,
            {
                "registration_enabled": True,
                "registration_approval": False,
                "registration_verify_email": True,
                "password_reset_by_mail": True,
                "setup_required": False,
            },
        ),
    ],
    ids=["open", "verified-without-approval"],
)
def test_version_reports_the_auth_settings(
    build_app: Callable[..., FastAPI], auth: dict, expected: dict, *, seeded: bool
) -> None:
    app = build_app(auth=auth)
    if seeded:
        seed_user(username="alice", email="alice@example.com", password=GOOD_PASSWORD)

    res = TestClient(app).get("/version/")

    assert res.json()["auth"] == {"enabled": True, **expected}
