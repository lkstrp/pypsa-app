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


def test_the_offset_ends_at_int64(client: TestClient) -> None:
    for path in PATHS:
        assert client.get(path, params={"offset": 10**30}).status_code == 422
        last = client.get(path, params={"offset": 2**63 - 1})
        assert last.status_code == 200
        assert last.json()["data"] == []
