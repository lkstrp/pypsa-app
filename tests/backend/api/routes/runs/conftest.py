"""Fixtures shared by the run route tests."""

import pytest
from fastapi import APIRouter

from pypsa_app.backend.api.routes.runs import router as runs_router
from tests.support.configs import stub_workflow_files


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((runs_router, "/runs"),)


@pytest.fixture(autouse=True)
def workflow_files(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fake checkouts here have no commit, so the default is served as absent."""
    stub_workflow_files(monkeypatch)
