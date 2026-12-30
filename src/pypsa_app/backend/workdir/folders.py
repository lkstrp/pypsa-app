"""What a folder on disk is, read without running git.

Folders are compared by identity, as links and a case-insensitive file system give
one folder several spellings.
"""

from __future__ import annotations

import os
from pathlib import Path

from runner import APP_DIR


def resolve_folder(path: Path) -> Path:
    """Return `path` with its links resolved, whether or not it exists."""
    return Path(os.path.realpath(path))


def folder_identity(path: Path) -> str:
    """Return the file-system identity of an existing folder."""
    stat = path.stat()
    return f"{stat.st_dev}:{stat.st_ino}"


def same_folder(path: Path, other: Path) -> bool:
    """Return True when both paths reach one folder."""
    try:
        return path.samefile(other)
    except OSError:
        return False


def is_folder(path: Path) -> bool:
    """Return True for a folder, and False for one that cannot be reached."""
    return os.path.isdir(path)  # noqa: PTH112 `Path.is_dir` raises PermissionError


def refusal(path: Path, *, home: Path, data_dir: Path) -> str | None:
    """Return why the folder at `path` cannot be a project, or None when it can."""
    path = resolve_folder(path)
    if path == Path(path.anchor):
        return "the file system root cannot be a project"
    if not is_folder(path):
        return f"directory not found: {path.name}"
    reason = _protected(path, resolve_folder(home), resolve_folder(data_dir))
    if reason is None and not os.access(path, os.R_OK | os.X_OK):
        reason = "is not readable"
    if reason is None and not _takes_app_files(path):
        reason = f"is not writable, the app keeps its files in {APP_DIR}/ inside it"
    return None if reason is None else f"{path.name} {reason}"


def _takes_app_files(path: Path) -> bool:
    """Return True when the app's folder in `path` can be written or made."""
    app_dir = path / APP_DIR
    target = app_dir if os.path.lexists(app_dir) else path
    return os.path.isdir(target) and os.access(target, os.W_OK | os.X_OK)  # noqa: PTH112


def _protected(path: Path, home: Path, data_dir: Path) -> str | None:
    """Return what is wrong with where the existing folder `path` lies."""
    own = folder_identity(path)
    if own in _lineage(home):
        return "is the home folder or holds it, choose a folder inside it"
    if own in _lineage(data_dir):
        return "is or holds the app's data folder, choose another --data-dir"
    if is_folder(data_dir) and folder_identity(data_dir) in _lineage(path):
        return "is inside the app's data folder"
    return None


def _lineage(path: Path) -> set[str]:
    """Return the identities of `path` and its parents, as far as they exist."""
    return {
        folder_identity(folder)
        for folder in (path, *path.parents)
        if os.path.exists(folder)  # noqa: PTH110 `Path.exists` raises PermissionError
    }


def inside_repository(path: Path) -> bool:
    """Return True when a parent folder of `path` holds a `.git` entry."""
    return any((parent / ".git").exists() for parent in path.parents)
