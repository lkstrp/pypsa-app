"""The test git helper, traced through real git."""

from __future__ import annotations

from typing import TYPE_CHECKING

from tests.support.git import git
from tests.support.study import local_git_repo

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def test_a_commit_starts_no_background_maintenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    git("init", "-b", "main", cwd=repo)
    trace = tmp_path / "trace"
    monkeypatch.setenv("GIT_TRACE", str(trace))

    git("commit", "--allow-empty", "-m", "c", cwd=repo)

    traced = trace.read_text()
    assert "commit" in traced
    assert "maintenance run" not in traced


def test_the_sample_repository_starts_no_background_maintenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace = tmp_path / "trace"
    monkeypatch.setenv("GIT_TRACE", str(trace))

    local_git_repo(tmp_path)

    traced = trace.read_text()
    assert "commit" in traced
    assert "maintenance run" not in traced
