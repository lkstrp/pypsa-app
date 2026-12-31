"""The opaque-Redis session layer: sliding expiry and identity resolution.

touch() slides a session's TTL back to the full window, but only once it has
passed the half-life, so a busy session is not re-written on every request.
resolve_current_user answers from the session id alone.
"""

from typing import Annotated, Any
from unittest.mock import Mock

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_current_user_optional, get_db
from pypsa_app.backend.auth import authenticate
from pypsa_app.backend.auth.session import SessionStore
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import User, UserRole
from pypsa_app.backend.settings import SESSION_COOKIE_NAME
from tests.support.fakes.redis import FakeRedis
from tests.support.schema import install_schema
from tests.support.settings import settings_override
from tests.support.users import seed_user


def _store_over(fake: Any) -> SessionStore:
    """A real SessionStore wired to the given redis client."""
    store = SessionStore.__new__(SessionStore)
    store.redis_client = fake
    return store


def _store_with(ttl: int) -> tuple[SessionStore, FakeRedis]:
    """A store whose `session:some-session` key reports `ttl` remaining.

    -2 leaves the key out; -1 makes it a key without expiry.
    """
    fake = FakeRedis()
    if ttl == -1:
        fake.sadd("session:some-session", "persistent")
    elif ttl != -2:
        fake.setex("session:some-session", ttl, "user")
    return _store_over(fake), fake


@pytest.fixture
def migrated_db(tmp_path) -> None:
    """A migrated sqlite database in server mode, isolated per test."""
    settings_override(
        mode="server", infra={"database_url": f"sqlite:///{tmp_path}/test.db"}
    )
    install_schema()


def test_closing_the_store_closes_its_client() -> None:
    client = Mock()

    _store_over(client).close()

    client.close.assert_called_once_with()


# --- SessionStore.touch half-life rule --------------------------------------


@pytest.mark.parametrize("missing_ttl", [-2, -1])
def test_touch_ignores_a_missing_or_persistent_session(missing_ttl: int) -> None:
    """-2 is no key, -1 is a key with no expiry. Neither is ours to extend."""
    settings_override(mode="server", auth={"session_ttl": 1000})
    store, fake = _store_with(ttl=missing_ttl)

    store.touch("some-session")

    assert fake.expire_calls == []


# --- SessionStore per-user session index ------------------------------------


# --- resolve_current_user over a session id ---------------------------------


def test_authenticated_request_slides_expiry(migrated_db, fake_session_store) -> None:
    uid = seed_user(username="alice", role=UserRole.MEMBER)
    session_id = fake_session_store.create_session(uid)
    fake_session_store.set_ttl(session_id, 10)  # well under the half-life

    with new_session() as db:
        resolved = authenticate.resolve_current_user(db, session_id)

    assert resolved is not None
    assert resolved.username == "alice"
    assert fake_session_store.ttl_of(session_id) == fake_session_store.ttl


def test_role_change_is_visible_on_the_next_request(
    migrated_db, fake_session_store
) -> None:
    uid = seed_user(username="bob", role=UserRole.MEMBER)
    session_id = fake_session_store.create_session(uid)

    with new_session() as db:
        first = authenticate.resolve_current_user(db, session_id)
        assert first is not None
        assert first.role == UserRole.MEMBER

    with new_session() as s:
        s.get(User, uid).role = UserRole.ADMIN
        s.commit()

    with new_session() as db:
        second = authenticate.resolve_current_user(db, session_id)
        assert second is not None
        assert second.role == UserRole.ADMIN


def test_session_store_needs_redis() -> None:
    settings_override(mode="local")

    with pytest.raises(RuntimeError, match="needs Redis"):
        SessionStore()


@pytest.mark.parametrize("session_id", [None, "no-such-session"])
def test_a_missing_or_unknown_session_id_is_signed_out(
    fake_session_store, session_id: str | None
) -> None:
    settings_override(mode="server")

    assert authenticate.resolve_current_user(None, session_id) is None


def test_auth_off_resolves_the_system_user_whatever_the_id(tmp_path) -> None:
    settings_override(mode="local", app={"data_dir": str(tmp_path)})
    install_schema()
    system = seed_user(username="system", role=UserRole.ADMIN)
    with new_session() as db:
        for session_id in (None, "junk"):
            resolved = authenticate.resolve_current_user(db, session_id)
            assert resolved is not None
            assert resolved.id == system


def test_dependency_caches_the_id_and_rereads_the_row(
    migrated_db, fake_session_store
) -> None:
    """The middleware resolves first and closes its db; the route dep resolves
    again with its own. The route must get a live row from its own session, not
    the detached one the middleware left behind."""
    uid = seed_user(username="carol", role=UserRole.MEMBER)
    session_id = fake_session_store.create_session(uid)
    seen: list[User | None] = []
    states: list[object] = []

    app = FastAPI()

    @app.get("/who")
    def who(
        request: Request, db: Annotated[Session, Depends(get_db)]
    ) -> dict[str, str]:
        user = get_current_user_optional(request, db)
        states.append(request.state.user_id)
        with new_session() as other_db:
            again = get_current_user_optional(request, other_db)
            seen.extend([user, again])
            assert again is not None
            assert other_db.get(User, again.id) is again
        return {}

    client = TestClient(app, cookies={SESSION_COOKIE_NAME: session_id})
    assert client.get("/who").status_code == 200
    assert states == [uid]
    first, second = seen
    assert first is not None
    assert second is not first
    assert second.id == first.id
    assert second.username == "carol"
