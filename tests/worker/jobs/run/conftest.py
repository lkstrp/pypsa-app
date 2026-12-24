"""Fixtures shared by the run job tests."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.worker.jobs.run.helpers import (
    RunWorld,
    _backend,
    _make_checkout_dir,
    _project,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


@pytest.fixture
def run_world(db: Session) -> RunWorld:
    """A project with a clone dir and an active backend, the run job prologue."""
    project = _project(db)
    _make_checkout_dir(project)
    return RunWorld(project, _backend(db))
