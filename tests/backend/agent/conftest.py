"""Fixtures shared by the agent tests."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.support.settings import settings_override
from tests.support.users import add_project, add_user

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, User


@pytest.fixture
def owned_project(engine_db: Session, tmp_path: Path) -> tuple[User, Project]:
    """A server-mode project and its owner, with the data dir under tmp_path."""
    settings_override(mode="server", app={"data_dir": str(tmp_path)})
    user = add_user(engine_db)
    return user, add_project(engine_db, user)
