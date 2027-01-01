"""Who a request is: the system user with auth off, a cookie's sign-in with it on."""

from typing import Annotated

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_current_user_optional, get_db
from pypsa_app.backend.auth.authenticate import ensure_system_user, resolve_current_user
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import LedgerEntry, User, UserRole
from pypsa_app.backend.settings import SESSION_COOKIE_NAME
from tests.support.sign_ins import sign_in
from tests.support.users import GOOD_PASSWORD, add_user


class TestAuthOff:
    @pytest.fixture
    def settings_overrides(self) -> dict[str, object]:
        """Local mode, the only one with a system user, has no postgres leg."""
        return {"mode": "local"}

    def test_ensure_system_user_reuses_a_case_variant_row(self, db: Session) -> None:
        """A stored `System` is the system user, not a collision on the lower index."""
        seeded = db.scalar(select(User).where(User.username == "system"))
        seeded.username = "System"
        db.commit()

        assert ensure_system_user(db).id == seeded.id
        assert (
            db.scalar(select(func.count()).where(func.lower(User.username) == "system"))
            == 1
        )

    @pytest.mark.parametrize("secret", [None, "junk"])
    def test_everybody_is_the_system_user(
        self, db: Session, secret: str | None
    ) -> None:
        assert resolve_current_user(db, secret).username == "system"

    def test_a_new_system_user_gets_no_credit(self, db: Session) -> None:
        db.delete(db.scalar(select(User).where(User.username == "system")))
        db.commit()

        ensure_system_user(db)

        assert db.scalars(select(LedgerEntry)).all() == []


class TestAuthOn:
    @pytest.fixture
    def settings_overrides(self) -> dict[str, object]:
        return {"mode": "server", "app": {"base_url": "http://localhost"}}

    @pytest.mark.parametrize("secret", [None, "", "no-such-sign-in"])
    def test_a_missing_or_unknown_secret_is_signed_out(
        self, db: Session, secret: str | None
    ) -> None:
        assert resolve_current_user(db, secret) is None

    def test_a_role_change_is_visible_on_the_next_request(self, db: Session) -> None:
        bob = add_user(db, username="bob", password=GOOD_PASSWORD)
        secret = sign_in(bob.id)
        roles = []

        for role in (UserRole.MEMBER, UserRole.ADMIN):
            bob.role = role
            db.commit()
            with new_session() as request_db:
                roles.append(resolve_current_user(request_db, secret).role)

        assert roles == [UserRole.MEMBER, UserRole.ADMIN]

    def test_the_dependency_caches_the_id_and_rereads_the_row(
        self, db: Session
    ) -> None:
        """The middleware resolves first and closes its db; the route dep resolves
        again with its own. The route must get a live row from its own session, not
        the detached one the middleware left behind."""
        carol = add_user(db, username="carol", password=GOOD_PASSWORD)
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

        client = TestClient(app, cookies={SESSION_COOKIE_NAME: sign_in(carol.id)})
        assert client.get("/who").status_code == 200
        assert states == [carol.id]
        first, second = seen
        assert first is not None
        assert second is not first
        assert second.id == first.id
