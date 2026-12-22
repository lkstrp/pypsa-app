"""Shared helpers of the runner tests: fake command shims with canned output."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def write_executable(directory: Path, name: str, body: str) -> Path:
    """Write `body` as the executable `directory/name`, creating the directory."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(body)
    path.chmod(0o755)
    return path


def prepend_path(monkeypatch: pytest.MonkeyPatch, directory: Path) -> None:
    """Put `directory` first on PATH for the test."""
    monkeypatch.setenv("PATH", f"{directory}{os.pathsep}{os.environ['PATH']}")
