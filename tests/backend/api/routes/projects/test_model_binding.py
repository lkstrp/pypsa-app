"""Project routes: creating a project bound to a registry model, cloning it."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from knowledge import Registry
from pypsa_app.backend.models import Project
from tests.support.knowledge import FIXTURE_TREE
from tests.support.settings import settings_override
from tests.support.users import add_project, add_user, authenticate_as

ALPHA = Registry.open(FIXTURE_TREE).manifest("alpha").workflow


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


def _project(app: FastAPI, db: Session, **fields: object) -> Project:
    owner = add_user(db)
    project = add_project(db, owner)
    for key, value in fields.items():
        setattr(project, key, value)
    db.commit()
    authenticate_as(app, owner)
    return project


def _clone(app: FastAPI, project: Project, body: dict[str, object]):
    return TestClient(app).post(f"/projects/{project.id}/workflow", json=body)


@pytest.mark.parametrize(
    ("body", "ref"),
    [
        ({"workflow": "alpha"}, ALPHA.pinned_ref),
        ({"workflow": "alpha", "ref": "deadbeef"}, "deadbeef"),
    ],
    ids=["pins-the-manifest-ref", "ref-override"],
)
def test_clone_by_id_binds_the_model(
    app: FastAPI, db: Session, body: dict[str, object], ref: str
) -> None:
    project = _project(app, db)

    res = _clone(app, project, body)

    assert res.status_code == 202, res.text
    db.refresh(project)
    assert project.model_id == "alpha"
    assert project.workflow_url == ALPHA.repository
    assert project.workflow_ref == ref


def test_clone_by_raw_url_binds_no_model(app: FastAPI, db: Session) -> None:
    project = _project(app, db, model_id="alpha")

    res = _clone(app, project, {"workflow": "https://example.com/w.git", "ref": "main"})

    assert res.status_code == 202, res.text
    db.refresh(project)
    assert project.model_id is None
    assert project.workflow_url == "https://example.com/w.git"
    assert project.workflow_ref == "main"


@pytest.mark.parametrize("bound", [True, False], ids=["bound", "unbound-takes-default"])
def test_clone_with_an_empty_body_clones_the_projects_or_default_model(
    app: FastAPI, db: Session, *, bound: bool
) -> None:
    project = _project(app, db, **({"model_id": "alpha"} if bound else {}))

    res = _clone(app, project, {})

    assert res.status_code == 202, res.text
    db.refresh(project)
    assert project.model_id == "alpha"
    assert project.workflow_url == ALPHA.repository
    assert project.workflow_ref == ALPHA.pinned_ref


@pytest.mark.parametrize("route", ["create", "clone"])
def test_an_unknown_model_id_is_a_422_listing_the_registry(
    app: FastAPI, db: Session, route: str
) -> None:
    project = _project(app, db)

    if route == "create":
        res = TestClient(app).post("/projects/", json={"model": "nonsense"})
    else:
        res = _clone(app, project, {"workflow": "nonsense"})

    assert res.status_code == 422, res.text
    assert "alpha" in res.json()["detail"]


def test_a_conflicting_clone_after_binding_is_a_409_naming_the_model(
    app: FastAPI, db: Session
) -> None:
    project = _project(
        app, db, model_id="alpha", workflow_url=ALPHA.repository, workflow_error="x"
    )

    res = _clone(app, project, {"workflow": "https://example.com/other.git"})

    assert res.status_code == 409, res.text
    assert "alpha" in res.json()["detail"]
