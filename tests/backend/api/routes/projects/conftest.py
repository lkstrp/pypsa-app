"""Fixtures shared by the project route tests."""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.api.routes.project_networks import (
    router as project_networks_router,
)
from pypsa_app.backend.api.routes.projects import local_router as projects_local_router
from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.services.projects import publish as hub
from pypsa_app.backend.settings import current
from pypsa_app.backend.workdir.paths import project_dir
from tests.backend.api.routes.projects.helpers import BIG
from tests.support.hubstore import hub_bucket
from tests.support.katalog import katalog  # noqa: F401
from tests.support.settings import settings_override
from tests.support.workdir import put_file

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fastapi import APIRouter, FastAPI
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    # Local router first, matching main._include_routers, so /browse isn't
    # swallowed by GET /{project_id}.
    return (
        (projects_local_router, "/projects"),
        (projects_router, "/projects"),
        (project_networks_router, "/projects"),
    )


@pytest.fixture
def local(store_env, app: FastAPI) -> tuple[Session, Project, FastAPI]:
    db, _user, project = store_env
    return db, project, app


@pytest.fixture
def hubenv(
    store_env, app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Session, Project, FastAPI]]:
    """A server-mode hub with a bucket, where `big.nc` is a dangling lazy link."""
    db, _user, project = store_env
    for _ in hub_bucket(monkeypatch):
        settings_override(mode="server", store={"lazy_min_bytes": 100})
        app.state.file_host_origin = current().store.file_host_url
        put_file(project, "results/big.nc", BIG)
        put_file(project, "results/small.csv", b"abc")
        hub.request_publish(db, project.id, cause="write")
        db.commit()
        assert hub.publish_project(project.id).version == 1
        shutil.rmtree(project_dir(project))
        hub.ensure_current(project.id)
        assert not (project_dir(project) / "results/big.nc").exists()
        yield db, project, app
