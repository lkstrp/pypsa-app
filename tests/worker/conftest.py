"""The app world, registered for the worker suite."""

import pytest

from tests.support.configs import stub_workflow_files
from tests.support.worlds import *  # noqa: F403


@pytest.fixture(autouse=True)
def workflow_files(monkeypatch: pytest.MonkeyPatch) -> None:
    """The worker suite's checkouts are marked, not committed, so the workflow
    default reads as absent."""
    stub_workflow_files(monkeypatch)
