"""The agent's file door: reads and explicit fetches of project files."""

from __future__ import annotations

import asyncio
from bisect import bisect_left
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from pypsa_app.backend.errors import ConflictError, NotFoundError, UnprocessableError
from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.projects import files
from pypsa_app.backend.services.projects.workdir import read_workdir_file
from pypsa_app.backend.workdir.paths import has_source, no_source_detail

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.services.access.policy import Access
    from pypsa_app.backend.services.projects.file_state import FileState

# Most paths one fetch_files call may name.
MAX_FETCH_PATHS = 100

# Worst first, the state a path reports when its files differ.
_WORST_FIRST = ("live", "missing", "present")


@dataclass(frozen=True)
class FetchedPath:
    """One requested path: its worst file state and the size of what it holds."""

    path: str
    state: str
    files: int
    size: int | None
    detail: str | None


async def read_project_file(
    db: Session, access: Access, path: str, limit: int
) -> bytes:
    """Up to `limit` bytes of a project file, a lazy link fetched into the tier first.

    Raises `ConflictError` for a file blocked by a live run. A missing file of a
    project with no source also carries the reason.
    """
    require(access, ProjectRole.EDITOR)
    state = await files.materialize_file(db, access.project, path)
    if state.state == "live":
        msg = f"{files.STATE_ERRORS['live'][1]}: {state.path}"
        raise ConflictError(msg)
    try:
        return await asyncio.to_thread(read_workdir_file, access.project, path, limit)
    except NotFoundError:
        files.raise_unless_servable(access.project, state)
        raise


def _aggregate(project: Project, path: str, group: list[FileState]) -> FetchedPath:
    worst = next(s for s in _WORST_FIRST if any(f.state == s for f in group))
    sizes = [f.size for f in group if f.size is not None]
    detail = None
    if worst == "live":
        detail = files.STATE_ERRORS["live"][1]
    elif worst == "missing":
        detail = "not found"
        if not has_source(project):
            detail = f"{detail}. {no_source_detail(project)}"
    return FetchedPath(path, worst, len(group), sum(sizes) if sizes else None, detail)


async def fetch_project_files(
    db: Session, access: Access, paths: list[str]
) -> list[FetchedPath]:
    """Bring each path, a file or directory, into the hub tier, one result per path."""
    require(access, ProjectRole.EDITOR)
    project = access.project
    if len(paths) > MAX_FETCH_PATHS:
        msg = f"At most {MAX_FETCH_PATHS} paths per fetch, got {len(paths)}"
        raise UnprocessableError(msg)
    wanted = [files.normalize(p) for p in paths]
    states = await files.materialize(db, project, list(dict.fromkeys(wanted)))
    return await asyncio.to_thread(_aggregate_paths, project, paths, wanted, states)


def _aggregate_paths(
    project: Project, paths: list[str], wanted: list[str], states: list[FileState]
) -> list[FetchedPath]:
    """One result per requested path, in order, each state is indexed once."""
    ordered = sorted(states, key=lambda s: s.path)
    keys = [s.path for s in ordered]
    cache: dict[str, FetchedPath] = {}
    out = []
    for path, w in zip(paths, wanted, strict=True):
        if w not in cache:
            group = []
            if w == "":
                group = ordered
            else:
                lo = bisect_left(keys, w)
                while lo < len(keys) and keys[lo] == w:
                    group.append(ordered[lo])
                    lo += 1
                start = bisect_left(keys, w + "/")
                end = bisect_left(keys, w + "0")  # "0" is the char after "/"
                group.extend(ordered[start:end])
            cache[w] = _aggregate(project, w, group)
        out.append(replace(cache[w], path=path))
    return out
