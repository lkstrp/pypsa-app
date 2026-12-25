"""Plant a nested repository whose config names a command to run."""

from __future__ import annotations

import os
import shlex
from typing import TYPE_CHECKING

from tests.support.git import git

if TYPE_CHECKING:
    from pathlib import Path


def commit_gitlink(workdir: Path, name: str = "sub") -> None:
    """Commit a nested repository `name` to `workdir` as a gitlink.

    `workdir` is an existing checkout.
    """
    sub = workdir / name
    sub.mkdir()
    git("init", cwd=sub)
    (sub / "f").write_text("one\n")
    git("add", "f", cwd=sub)
    git("commit", "-m", "sub", cwd=sub)
    (workdir / ".gitmodules").write_text(
        f'[submodule "sub"]\n\tpath = {name}\n\turl = ./{name}\n'
    )
    git("add", ".gitmodules", name, cwd=workdir)
    git("commit", "-m", "add sub", cwd=workdir)


def plant_filter(workdir: Path, marker: Path, name: str = "sub") -> None:
    """Make the nested repository `name` run a clean filter that creates `marker`."""
    sub = workdir / name
    command = f"touch {shlex.quote(str(marker))}; cat"
    git("config", "filter.x.clean", command, cwd=sub)
    (sub / ".git" / "info").mkdir(exist_ok=True)
    (sub / ".git" / "info" / "attributes").write_text("f filter=x\n")
    # Same size and a new mtime, so git has to hash the file to compare it.
    target = sub / "f"
    target.write_text(target.read_text().swapcase())
    os.utime(target, (1_000_000_000, 1_000_000_000))


def plant_uploadpack(workdir: Path, marker: Path) -> None:
    """Make a recursing fetch in `workdir` create `marker`."""
    sub = workdir / "sub"
    command = f"touch {shlex.quote(str(marker))}; git-upload-pack"
    git("config", "remote.origin.url", str(sub), cwd=sub)
    git("config", "remote.origin.uploadpack", command, cwd=sub)
    git(
        "config",
        "-f",
        ".gitmodules",
        "submodule.sub.fetchRecurseSubmodules",
        "true",
        cwd=workdir,
    )
