"""A shallow clone at a pin, and the git state a restore has to give back."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from tests.support.git import git

if TYPE_CHECKING:
    from pathlib import Path

PIN_BYTES = 200_000


def pinned_clone(root: Path) -> tuple[Path, str]:
    """A depth-1 clone of a two-commit origin under `root`, and its pin.

    The pin holds `PIN_BYTES` of random data, so a bundle that repeats it is large.
    """
    origin = root / "origin"
    origin.mkdir()
    git("init", "-q", "-b", "main", cwd=origin)
    for n in (1, 2):
        (origin / "f.txt").write_text(f"v{n}\n")
        (origin / "big.bin").write_bytes(os.urandom(PIN_BYTES))
        git("add", ".", cwd=origin)
        git("commit", "-q", "-m", f"c{n}", cwd=origin)
    clone = root / "clone"
    git("clone", "-q", "--depth=1", origin.as_uri(), str(clone), cwd=root)
    return clone, git("rev-parse", "HEAD", cwd=clone)


def commit_file(repo: Path, name: str, text: str) -> str:
    """Commit one file and return the new HEAD."""
    (repo / name).write_text(text)
    git("add", name, cwd=repo)
    git("commit", "-q", "-m", name, cwd=repo)
    return git("rev-parse", "HEAD", cwd=repo)


def commit_on_app_ref(repo: Path, name: str, text: str) -> None:
    """Commit one changed file on `refs/pypsa-app/<name>`. HEAD and index stay."""
    index = git("write-tree", cwd=repo)
    (repo / "f.txt").write_text(text)
    git("add", "f.txt", cwd=repo)
    tree = git("write-tree", cwd=repo)
    commit = git("commit-tree", tree, "-p", "HEAD", "-m", name, cwd=repo)
    git("update-ref", f"refs/pypsa-app/{name}", commit, cwd=repo)
    git("read-tree", index, cwd=repo)


def git_state(repo: Path) -> dict[str, object]:
    """HEAD, its branch, the app's refs, the shallow boundary and what they reach."""
    lines = git(
        "for-each-ref", "--format=%(refname) %(objectname)", "refs/pypsa-app/", cwd=repo
    ).splitlines()
    refs = dict(line.split(" ") for line in lines if "/shallow/" not in line)
    shallow = repo / ".git" / "shallow"
    return {
        "head": git("rev-parse", "HEAD", cwd=repo),
        "branch": git("branch", "--show-current", cwd=repo),
        "refs": refs,
        "shallow": sorted(shallow.read_text().split()) if shallow.exists() else [],
        "objects": sorted(
            line.split(" ")[0]
            for line in git(
                "rev-list", "--objects", "HEAD", *refs, cwd=repo
            ).splitlines()
        ),
    }


def assert_fsck_clean(repo: Path) -> None:
    """Check that no object is missing or broken. git exits non-zero on one."""
    git("fsck", "--full", "--strict", cwd=repo)
