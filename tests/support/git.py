"""Run a real git command with a throwaway test identity."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

from pypsa_app.backend.workdir.paths import project_dir

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from pypsa_app.backend.models import Project


def git(*args: str, cwd: Path) -> str:
    """Run ``git *args`` in ``cwd`` under a fixed test identity, return stdout."""
    result = subprocess.run(
        ["git", "-c", "user.email=test@test", "-c", "user.name=test", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def mark_checkout(path: Path) -> None:
    """Leave what a clone leaves, as far as `is_checkout` cares: `.git/HEAD`."""
    (path / ".git").mkdir(parents=True, exist_ok=True)
    (path / ".git" / "HEAD").touch()


def clone_seeded(project: Project, root: Path, files: Mapping[str, str]) -> Path:
    """Clone a fresh origin of ``files`` into the project's workdir, return it.

    The origin lives at ``root / "origin"``. The workdir is left as
    `clone_workflow` leaves it, so the app dir never dirties the tree.
    """
    origin = root / "origin"
    origin.mkdir()
    git("init", "-b", "main", cwd=origin)
    for name, text in files.items():
        (origin / name).write_text(text)
    git("add", ".", cwd=origin)
    git("commit", "-m", "init", cwd=origin)
    wd = project_dir(project)
    wd.parent.mkdir(parents=True, exist_ok=True)
    git("clone", str(origin), str(wd), cwd=root)
    (wd / ".git" / "info" / "exclude").write_text(".pypsa-app/\n")
    return wd
