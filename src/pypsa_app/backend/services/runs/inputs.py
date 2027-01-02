"""List the data files a run reads that its commit does not hold, with hashes."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.services.projects.publish import undelivered_rows
from pypsa_app.backend.services.runs.folder import run_folder_for
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.text import utf8_text
from pypsa_app.backend.workdir import history
from pypsa_app.backend.workdir.git import ProjectFileError
from pypsa_app.backend.workdir.paths import (
    holds_no_inputs,
    project_dir,
    store_dir,
)
from pypsa_app.backend.workflows.profile import profile_for_project
from runner.plugin.pypsa_app_snapshot import hash_open, matches_any, walk_live
from runner.sitetier import tier_root

if TYPE_CHECKING:
    from collections.abc import Callable

    from pypsa_app.backend.models import Project

# Code in the project's VM decides what is there, so both are checked before each
# file is hashed. A file that has started is read to its end, so every retry gets on.
_HASH_SECONDS = 120.0
_MAX_FILE_BYTES = 100 << 30


@dataclass(frozen=True)
class InputFile:
    """A data input, without size and hash when `reason` says why."""

    path: str
    size: int | None
    hash: str | None
    reason: str | None


def collect_inputs(project: Project, config_text: str | None) -> list[InputFile]:
    """Return the data inputs of a run of `config_text`, sorted by path.

    Raises `ProjectFileError` for a file too large to hash and `UnavailableError`
    when hashing takes too long, after which another call goes on from there.
    """
    tracked = history.tracked_paths(project)
    # Asked before the walk, so a file delivered meanwhile is in one of the two.
    undelivered = undelivered_rows(project)
    walked = walk_live(
        project_dir(project),
        Path(tier_root(str(store_dir()))),
        skip=_skip(project, config_text),
        hasher=_bounded_hasher(),
    )
    found = [InputFile(r.path, r.size, r.hash, None) for r in undelivered]
    # The walk's rows come later, so they win.
    found += [InputFile(r.path, r.size, r.hash, None) for r in walked.files]
    found += [InputFile(s.path, None, None, s.reason) for s in walked.skipped]
    inputs = {
        item.path: item
        for item in map(_printable, (f for f in found if f.path not in tracked))
    }
    return [inputs[path] for path in sorted(inputs)]


def _bounded_hasher() -> Callable[[BinaryIO, str], str]:
    """Return a `walk_live` hasher that refuses a file over the size or time limit."""
    deadline = time.monotonic() + _HASH_SECONDS

    def hasher(file: BinaryIO, path: str) -> str:
        if os.fstat(file.fileno()).st_size > _MAX_FILE_BYTES:
            name = utf8_text(path)
            msg = (
                f"{name!r} is larger than the {_MAX_FILE_BYTES >> 30} GB a run's "
                "input may have. Move it out of the project."
            )
            raise ProjectFileError(msg)
        if time.monotonic() > deadline:
            msg = (
                "The project's data files took too long to hash. "
                "Try again to go on with the rest."
            )
            raise UnavailableError(msg)
        return hash_open(file)

    return hasher


def _printable(item: InputFile) -> InputFile:
    """Return `item`, as invalid under a printable name when its name is not UTF-8."""
    path = utf8_text(item.path)
    return item if path == item.path else InputFile(path, None, None, "invalid")


def _skip(project: Project, config_text: str | None) -> Callable[[str], bool]:
    """Return the `walk_live` predicate of what a run reads no data from."""
    profile = profile_for_project(project)
    solved = profile.run.verify.get("solved") if profile else None
    results = solved.split("/")[0] if solved else "results"
    folder = run_folder_for(project, config_text)
    own = None if folder is None else f"{results}/{folder}/"
    patterns = settings.store.exclude_patterns

    def skip(path: str) -> bool:
        is_folder = path.endswith("/")
        rel = path.removesuffix("/")
        if matches_any(rel, patterns):
            return True
        if is_folder and holds_no_inputs(rel):
            return True
        if not path.startswith(f"{results}/"):
            return False
        if own is None:
            return True
        # The run's own folder stays, with the folders leading to it.
        return not (path.startswith(own) or (is_folder and own.startswith(path)))

    return skip
