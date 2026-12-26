"""Projects with a materialized workdir and no database behind them."""

import uuid
from pathlib import Path

import pytest

from pypsa_app.backend.models import Project
from tests.support.settings import settings_override
from tests.support.workdir import materialize


@pytest.fixture
def project(tmp_path: Path) -> Project:
    """A project in the store, its checkout ready."""
    settings_override(app={"data_dir": str(tmp_path)})
    project = Project(id=uuid.uuid4(), name="p", workflow_sha="a" * 40)
    materialize(project)
    return project


@pytest.fixture
def registered(tmp_path: Path) -> Project:
    """A project registered on a directory the user owns, outside the store."""
    settings_override(app={"data_dir": str(tmp_path)})
    owned = tmp_path / "my-workflow"
    project = Project(id=uuid.uuid4(), name="registered", path=str(owned))
    materialize(project)
    return project


@pytest.fixture(params=["project", "registered"])
def either(request: pytest.FixtureRequest) -> Project:
    """A project in the store and a project registered on its own directory."""
    return request.getfixturevalue(request.param)
