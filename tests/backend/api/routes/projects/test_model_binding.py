"""Project routes: creating a project bound to a registry model."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from tests.support.knowledge import FIXTURE_TREE
from tests.support.settings import settings_override
from tests.support.users import add_user, authenticate_as


@pytest.fixture(autouse=True)
def _fixture_registry() -> None:
    settings_override(
        app={"knowledge_dir": str(FIXTURE_TREE), "default_model": "alpha"}
    )


def _create(app: FastAPI, db: Session, body: dict[str, object]) -> dict[str, object]:
    authenticate_as(app, add_user(db))
    res = TestClient(app).post("/projects/", json=body)
    assert res.status_code == 201, res.text
    return res.json()


@pytest.mark.parametrize(
    ("body", "model_id"),
    [({"model": "alpha"}, "alpha"), ({}, "alpha"), ({"model": None}, None)],
    ids=["registry-id", "default-model", "explicit-null"],
)
def test_create_binds_the_requested_or_default_model(
    app: FastAPI, db: Session, body: dict[str, object], model_id: str | None
) -> None:
    assert _create(app, db, body)["model_id"] == model_id


def test_an_unknown_model_id_is_a_422_listing_the_registry(
    app: FastAPI, db: Session
) -> None:
    authenticate_as(app, add_user(db))

    res = TestClient(app).post("/projects/", json={"model": "nonsense"})

    assert res.status_code == 422, res.text
    assert "alpha" in res.json()["detail"]
