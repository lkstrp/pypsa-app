"""A run's config endpoints serve the revision it pinned."""

import uuid

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.runs import router as runs_router
from pypsa_app.backend.models import (
    BackendType,
    ComputeBackendRow,
    Project,
    Run,
    RunStatus,
    User,
)
from tests.support.users import add_project

CONFIG_BODY = "run:\n  name: test\n"


# --- route seam -----------------------------------------------------------


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((runs_router, "/runs"),)


def _backend(db: Session) -> ComputeBackendRow:
    existing = db.scalar(select(ComputeBackendRow))
    if existing:
        return existing
    b = ComputeBackendRow(name="local", type=BackendType.SLURM_SSH)
    db.add(b)
    db.commit()
    return b


def _admin(db: Session) -> User:
    return db.scalar(select(User).where(User.username == "system"))


def _add_run(db: Session, project: Project) -> Run:
    run = Run(
        id=uuid.uuid4(),
        backend_id=_backend(db).id,
        project_id=project.id,
        workflow="pypsa-eur",
        status=RunStatus.COMPLETED,
    )
    db.add(run)
    db.commit()
    return run


def test_config_and_deviations_come_from_the_pinned_revision(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.models import Config, ConfigRevision
    from pypsa_app.backend.services.configs import resolve as config_resolve

    sha = "a" * 40
    monkeypatch.setattr(
        config_resolve, "show_file", lambda _p, _sha, _path: "a: 1\nb: 2\n"
    )
    project = add_project(db, _admin(db))
    project.workflow_sha = sha
    config = Config(project_id=project.id, name="mine")
    db.add(config)
    db.flush()
    revision = ConfigRevision(
        config_id=config.id,
        number=1,
        change_set=[{"path": "b", "op": "set", "value": 3}],
        workflow_sha=sha,
        created_by_kind="user",
    )
    db.add(revision)
    db.flush()
    run = _add_run(db, project)
    run.config_revision_id = revision.id
    run.configfile = "mine"
    db.commit()
    client = TestClient(app)

    assert client.get(f"/runs/{run.id}/config").text == "a: 1\nb: 3\n"
    body = client.get(f"/runs/{run.id}/config/deviations").json()
    assert body["base_sha"] == sha
    assert body["configfile"] == "mine"
    assert [d["path"] for d in body["deviations"]] == ["b"]


def test_config_endpoint_404_without_a_revision(app: FastAPI, db: Session) -> None:
    run = _add_run(db, add_project(db, _admin(db)))

    res = TestClient(app).get(f"/runs/{run.id}/config")

    assert res.status_code == 404


def test_config_endpoint_404_for_an_unknown_run(app: FastAPI) -> None:
    assert TestClient(app).get(f"/runs/{uuid.uuid4()}/config").status_code == 404
