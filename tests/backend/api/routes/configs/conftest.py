"""Fixtures shared by the config route tests."""

import pytest
from fastapi import APIRouter
from sqlalchemy.orm import Session

from pypsa_app.backend import jobs_nudge
from pypsa_app.backend.api.routes.project_configs import router as configs_router
from pypsa_app.backend.jobs_nudge import MemoryJobNudge
from pypsa_app.backend.models import Project, User
from pypsa_app.backend.services.configs import resolve
from tests.support.users import add_project, add_user

SHA = "a" * 40
DEFAULT = "solving:\n  solver: gurobi\ncountries: [DE, FR]\n"


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((configs_router, "/projects"),)


@pytest.fixture(autouse=True)
def workflow_files(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        resolve,
        "show_file",
        lambda _project, sha, path: DEFAULT if sha == SHA else None,
    )
    jobs_nudge.install(MemoryJobNudge())


@pytest.fixture
def owner(db: Session) -> User:
    return add_user(db)


@pytest.fixture
def project(db: Session, owner: User) -> Project:
    row = add_project(db, owner)
    row.workflow_sha = SHA
    db.commit()
    return row
