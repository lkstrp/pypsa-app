"""Fixtures shared by the monitor tests."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.backend.services.assistant.monitors.helpers import MonitorWorld
from tests.support.agent_monitors import add_session
from tests.support.users import add_project, add_user

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


@pytest.fixture
def monitor_world(db: Session) -> MonitorWorld:
    user = add_user(db)
    project = add_project(db, user)
    return MonitorWorld(user, project, add_session(db, user, project))
