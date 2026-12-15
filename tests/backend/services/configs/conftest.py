"""Fixtures shared by the config service tests."""

import pytest

from tests.support.configs import stub_workflow_files


@pytest.fixture
def files(monkeypatch: pytest.MonkeyPatch) -> dict[tuple[str, str], str]:
    """Workflow files by (sha, path), served in place of git."""
    return stub_workflow_files(monkeypatch)
