"""The /version bootstrap payload.

The frontend branches its whole bootstrap on this single response, so the
thing worth guarding here is that the basemap style URLs it needs for the
map lens ride along.
"""

import uuid

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.routes.version import router as version_router
from pypsa_app.backend.models import User, UserRole, UserStatus
from pypsa_app.backend.settings import Settings
from tests.support.settings import settings_override


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((version_router, "/version"),)


def test_version_carries_the_basemap_styles_and_billing_currency(
    app: FastAPI,
) -> None:
    response = TestClient(app).get("/version/")

    assert response.status_code == 200
    body = response.json()
    assert body["map_style_url"] == "https://tiles.openfreemap.org/styles/positron"
    assert body["map_style_url_dark"] == "https://tiles.openfreemap.org/styles/dark"
    assert body["currency"] == "EUR"


def test_map_style_url_is_not_server_only() -> None:
    """Both fields must be settable in local mode, not just server mode."""
    s = Settings(mode="local", app={"map_style_url": "https://x"})
    assert s.app.map_style_url == "https://x"


def _as_user(app: FastAPI, db: Session, role: UserRole) -> None:
    user = User(
        username=f"u-{uuid.uuid4().hex[:8]}", role=role, status=UserStatus.ACTIVE
    )
    db.add(user)
    db.commit()
    app.dependency_overrides[get_current_user_optional] = lambda: user


_CAPABILITIES = (
    "local_files",
    "feedback_enabled",
    "model_management",
    "instance_settings",
)


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_local_mode_configures_on_the_settings_page(app: FastAPI, db: Session) -> None:
    _as_user(app, db, UserRole.ADMIN)

    body = TestClient(app).get("/version/").json()

    assert [body[key] for key in _CAPABILITIES] == [
        True,
        True,
        "settings_page",
        "settings_page",
    ]


def test_server_mode_offers_the_admin_page_to_admins_only(
    app: FastAPI, db: Session
) -> None:
    settings_override(mode="server")
    client = TestClient(app)

    def capabilities() -> list[object]:
        body = client.get("/version/").json()
        return [body[key] for key in _CAPABILITIES]

    app.dependency_overrides[get_current_user_optional] = lambda: None
    assert capabilities() == [False, False, None, None]
    _as_user(app, db, UserRole.MEMBER)
    assert capabilities() == [False, False, None, None]
    _as_user(app, db, UserRole.ADMIN)
    assert capabilities() == [False, False, "admin_page", "admin_page"]
