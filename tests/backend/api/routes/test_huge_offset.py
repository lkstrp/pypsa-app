"""An offset past the signed 64-bit range answers 422, not 500.

Unbounded, it reached SQL and the driver raised an integer overflow.
"""

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.api.routes.runs import router as runs_router
from tests.support.users import add_user, authenticate_as

PATHS = ["/projects/", "/runs/"]


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((projects_router, "/projects"), (runs_router, "/runs"))


@pytest.fixture
def client(app: FastAPI, db: Session) -> TestClient:
    authenticate_as(app, add_user(db))
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("path", PATHS)
def test_offset_past_int64_is_rejected(client: TestClient, path: str) -> None:
    assert client.get(path, params={"offset": 10**30}).status_code == 422


@pytest.mark.parametrize("path", PATHS)
def test_offset_at_int64_max_returns_an_empty_page(
    client: TestClient, path: str
) -> None:
    response = client.get(path, params={"offset": 2**63 - 1})

    assert response.status_code == 200
    assert response.json()["data"] == []
