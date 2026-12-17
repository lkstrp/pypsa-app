"""A whitespace-only report or map name is refused, as a project name is."""

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.maps import router as maps_router
from pypsa_app.backend.api.routes.reports import router as reports_router
from tests.support.users import add_project, admin_user


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((maps_router, "/maps"), (reports_router, "/reports"))


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


@pytest.mark.parametrize("path", ["/reports/", "/maps/"])
def test_create_refuses_a_blank_name(
    client: TestClient, db: Session, path: str
) -> None:
    project = add_project(db, admin_user(db))
    res = client.post(path, json={"name": "   ", "project_id": str(project.id)})
    assert res.status_code == 422, res.text
    assert "name must not be blank" in res.text


@pytest.mark.parametrize("path", ["/reports/", "/maps/"])
def test_rename_refuses_a_blank_name(
    client: TestClient, db: Session, path: str
) -> None:
    project = add_project(db, admin_user(db))
    made = client.post(path, json={"name": "Real", "project_id": str(project.id)})
    assert made.status_code == 201, made.text
    made = made.json()
    res = client.put(
        f"{path}{made['id']}", json={"updated_at": made["updated_at"], "name": " "}
    )
    assert res.status_code == 422, res.text
    assert "name must not be blank" in res.text
