"""Fixtures shared by the agent route tests."""

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.api.routes.version import router as version_router
from pypsa_app.backend.models import Project
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.backend.api.routes.agent.helpers import (
    AGENT_PREFIX,
    _add_project,
    _caller,
    _create_session,
)
from tests.support.agent_llm import seed_agent_models
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend


@pytest.fixture(autouse=True)
def _default_model(db: Session) -> None:
    """One curated `default-model` row keeps the assistant `ready`, a test needing
    another set replaces it."""
    seed_agent_models(db, "default-model")


@pytest.fixture(autouse=True)
def _stub_backend_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    """`_add_backend` inserts a real row so dispatch and allowlist logic run for real.

    Every row resolves to a cheap stub, the adapter contract is tested elsewhere.
    """
    install_fake_backend(FakeComputeBackend())


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    """Applied on both database legs, so `db`-only tests run in this mode too."""
    return {"mode": "server", "agent": {"llm_api_key": "sk-test"}}


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    """The agent and version routers mounted at their production prefixes."""
    return (
        (agent_router, AGENT_PREFIX),
        (version_router, f"{API_V1_PREFIX}/version"),
    )


@pytest.fixture
def agent_client(app: FastAPI) -> TestClient:
    return TestClient(app)


@pytest.fixture
def project(db: Session) -> Project:
    """A project the authenticated caller owns."""
    return _add_project(db, _caller(db))


@pytest.fixture
def session_id(agent_client: TestClient, project: Project) -> str:
    """A fresh session in `project`, created through the route."""
    return _create_session(agent_client, str(project.id))
