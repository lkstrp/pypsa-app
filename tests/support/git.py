"""Run a real git command with a throwaway test identity."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Project
from pypsa_app.backend.workdir.paths import (
    ensure_app_dir,
    exclude_app_dir,
    project_dir,
)

if TYPE_CHECKING:
    import uuid
    from collections.abc import Mapping
    from pathlib import Path


# Detached auto maintenance drops its lock file while a test copies the repository.
_CONFIG = (
    "-c",
    "user.email=test@test",
    "-c",
    "user.name=test",
    "-c",
    "maintenance.auto=false",
)


def git(*args: str, cwd: Path) -> str:
    """Run ``git *args`` in ``cwd`` under a fixed test identity, return stdout."""
    result = subprocess.run(
        ["git", *_CONFIG, *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def mark_checkout(path: Path) -> None:
    """Leave the least git reads as a repository, one without a commit."""
    for folder in ("objects", "refs"):
        (path / ".git" / folder).mkdir(parents=True, exist_ok=True)
    (path / ".git" / "HEAD").write_text("ref: refs/heads/main\n")


def add_worktree(repo: Path, dest: Path) -> Path:
    """Add a linked worktree of ``repo`` at ``dest``, on a new branch of its name."""
    git("worktree", "add", "-b", dest.name, str(dest), cwd=repo)
    return dest


def clone_seeded(project: Project, root: Path, files: Mapping[str, str]) -> Path:
    """Clone a fresh origin of ``files`` into the project's workdir, return it.

    The origin lives at ``root / "origin"``. The workdir is left as
    a fill leaves it, so the app dir never dirties the tree.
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


def seed_workflow(project_id: uuid.UUID, origin: str | Path) -> str:
    """Check out the local repository ``origin`` into the project's workdir.

    The app dir is excluded from the tree, `workflow_url` and `workflow_sha` land on
    the row, and the checked-out sha is returned. HEAD is detached at the origin's HEAD.
    """
    with new_session() as db:
        project = db.get(Project, project_id)
        assert project is not None
        wd = project_dir(project)
        wd.parent.mkdir(parents=True, exist_ok=True)
        wd.mkdir(exist_ok=True)
        git("init", cwd=wd)
        git("fetch", str(origin), "HEAD", cwd=wd)
        git("checkout", "--detach", "FETCH_HEAD", cwd=wd)
        exclude_app_dir(wd)
        ensure_app_dir(project)
        sha = git("rev-parse", "HEAD", cwd=wd)
        project.workflow_url = str(origin)
        project.workflow_sha = sha
        db.commit()
    return sha


def user_commit(wd: Path, message: str = "mine") -> str:
    """Commit everything in ``wd`` as its user would, return the sha."""
    git("add", "-A", cwd=wd)
    git("commit", "-m", message, cwd=wd)
    return git("rev-parse", "HEAD", cwd=wd)


def parents_of(wd: Path, commit: str) -> list[str]:
    """The parents of a commit, first parent first."""
    return git("log", "-1", "--format=%P", commit, cwd=wd).split()


def history_ref_of(project_id: uuid.UUID) -> str:
    """The ref a registered folder's history is on."""
    return f"refs/pypsa-app/projects/{project_id}/history"


def block_app_ref(folder: Path, project_id: uuid.UUID) -> None:
    """Make the next commit in a registered folder fail: its ref is locked."""
    lock = folder / ".git" / f"{history_ref_of(project_id)}.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.touch()


def commits_on_top(wd: Path, fmt: str = "%an|%s") -> list[str]:
    """The commits a ``clone_seeded`` workdir has on its origin's, oldest first."""
    out = git("log", "--reverse", f"--format={fmt}", "origin/main..HEAD", cwd=wd)
    return out.splitlines()


def checkout_state(folder: Path) -> tuple[str, str, bytes]:
    """HEAD, its branch and the index, which the app leaves alone in a user's folder."""
    return (
        git("rev-parse", "HEAD", cwd=folder),
        git("symbolic-ref", "HEAD", cwd=folder),
        (folder / ".git" / "index").read_bytes(),
    )
