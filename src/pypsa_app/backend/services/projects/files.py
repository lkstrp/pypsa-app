"""The door to a project's files: the hub tree, whose lazy links fetch on open.

`peek` states paths without fetching, `materialize`
fetches each lazy link a path names into the hub tier.
"""

from __future__ import annotations

import asyncio
import posixpath
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.errors import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from pypsa_app.backend.services.projects.file_state import FileState
from pypsa_app.backend.services.projects.source import ensure_source_for_paths
from pypsa_app.backend.services.projects.template import is_unfilled
from pypsa_app.backend.services.runs.live import current_run_id
from pypsa_app.backend.workdir.paths import has_source, no_source_detail
from pypsa_app.backend.workdir.tree import (
    is_lazy_link,
    list_workdir,
    resolve_visible,
    resolve_workdir_file,
    visible_stat,
    walk_visible,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project

    # Supplies the walk state's entries, so many lookups parse it once.
    WalkEntries = Callable[[], dict[str, list[Any]]]


def _state_body(s: FileState) -> dict[str, Any]:
    out: dict[str, Any] = {"path": s.path, "state": s.state, "size": s.size}
    if s.run_id is not None:
        out["run_id"] = s.run_id
    return out


class LiveRunError(ConflictError):
    """A run is live, so the files are not settled."""

    file_state: FileState

    def extras(self) -> dict[str, Any]:
        return _state_body(self.file_state)


class MissingFileError(NotFoundError):
    """The file is not in the hub tree."""

    file_state: FileState

    def extras(self) -> dict[str, Any]:
        return _state_body(self.file_state)


FileStateError = LiveRunError | MissingFileError

STATE_ERRORS: dict[str, tuple[type[FileStateError], str]] = {
    "missing": (MissingFileError, "File not found"),
    "live": (LiveRunError, "A run is live; its files are not settled"),
}


def raise_unless_servable(project: Project, state: FileState) -> None:
    """Raise the error for a state the hub cannot serve.

    A missing file of a project with no source also carries the reason.
    """
    if state.state == "present":
        return
    cls, detail = STATE_ERRORS[state.state]
    message = f"{detail}: {state.path}"
    if state.state == "missing" and not has_source(project):
        message = f"{message}. {no_source_detail(project)}"
    err = cls(message)
    err.file_state = state
    raise err


def normalize(path: str) -> str:
    normalized = posixpath.normpath(path)
    return "" if normalized == "." else normalized


def file_names(project: Project, folder: str) -> list[str]:
    """Return the names of the visible files directly in `folder`.

    Empty when `folder` is no visible directory of the project.
    """
    try:
        entries = list_workdir(project, normalize(folder))
    except (NotFoundError, ForbiddenError):
        return []
    return [e.name for e in entries if e.kind == "file"]


def _lookup(project: Project, path: str) -> Path | None:
    """Return the hub target of `path` without fetching, None when there is none."""
    try:
        return resolve_visible(project, path, must_exist=True, fetch=False)
    except (NotFoundError, ForbiddenError):
        return None


def _states(
    project: Project,
    path: str,
    *,
    file_only: bool,
    fetch: bool,
    walk_entries: WalkEntries | None = None,
) -> list[FileState]:
    """Return the `present` states of a path, the file or each file under a directory.

    With `fetch` a lazy link is brought to the hub tier first, and the fetch's
    `BlobGoneError` or `UnavailableError` passes through. With `file_only` a
    directory is `missing`.
    """
    hub = _lookup(project, path)
    if hub is None:
        return [FileState(path, "missing")]
    if hub.is_file() or is_lazy_link(hub):
        if fetch:
            hub = resolve_workdir_file(project, path)
        return [_present(project, path, hub, walk_entries)]
    if file_only or not hub.is_dir():
        return [FileState(path, "missing")]
    listed = walk_visible(project, path, fetch=fetch)
    if not listed:
        return [FileState(path, "present")]
    out = []
    for rel, target in listed:
        out.append(_present(project, posixpath.join(path, rel), target, walk_entries))
    return out


def _present(
    project: Project, path: str, target: Path, walk_entries: WalkEntries | None
) -> FileState:
    """`present` with its size, `missing` for a lazy link ahead of its walk row."""
    try:
        size = visible_stat(project, path, target, walk_entries)[0]
    except FileNotFoundError:
        return FileState(path, "missing")
    return FileState(path, "present", size=size)


def _all_live(states: list[FileState], run_id: str) -> list[FileState]:
    """Return the states with every path not on the hub turned into `live`.

    Each path is turned once.
    """
    out: list[FileState] = []
    seen: set[str] = set()
    for state in states:
        if state.state == "present":
            out.append(state)
        elif state.path not in seen:
            seen.add(state.path)
            out.append(FileState(state.path, "live", run_id=run_id))
    return out


def _stamped(
    project: Project, state: FileState, walk_entries: WalkEntries | None = None
) -> FileState:
    """Return a `present` state with the hub file's mtime."""
    if state.state != "present":
        return state
    hub = _lookup(project, state.path)
    try:
        mtime_ns = (
            visible_stat(project, state.path, hub, walk_entries)[1]
            if hub is not None
            else None
        )
    except FileNotFoundError:
        return FileState(state.path, "missing")
    return replace(state, mtime_ns=mtime_ns)


def peek_on_disk(
    project: Project,
    paths: list[str],
    current_run: str | None,
    walk_entries: WalkEntries | None = None,
) -> list[FileState]:
    """`peek` for a caller that already read the live run, so no session is needed.

    `walk_entries` lets a caller peeking many paths parse the walk state once.
    """
    planned = [
        s
        for p in paths
        for s in _states(
            project,
            normalize(p),
            file_only=True,
            fetch=False,
            walk_entries=walk_entries,
        )
    ]
    if current_run is not None:
        planned = _all_live(planned, current_run)
    return [_stamped(project, s, walk_entries) for s in planned]


def peek(db: Session, project: Project, paths: list[str]) -> list[FileState]:
    """Return a state per path without fetching.

    Each path is a single file. A hub file, a lazy link included, is `present` (with
    size and `mtime_ns`); under a live run every other path is `live`; anything else
    is `missing`.
    """
    return peek_on_disk(project, paths, current_run_id(db, project))


def _materialize(
    project: Project, wanted: list[str], *, file_only: bool, fetch: bool
) -> list[FileState]:
    return [
        s
        for path in wanted
        for s in _states(project, path, file_only=file_only, fetch=fetch)
    ]


def _fill_and_refresh(db: Session, project: Project, paths: list[str]) -> None:
    if ensure_source_for_paths(db, project, paths):
        db.refresh(project)


async def fill_for_paths(db: Session, project: Project, paths: list[str]) -> None:
    """Fill an unfilled project when the template holds one of the current `paths`."""
    if is_unfilled(project):
        await asyncio.to_thread(_fill_and_refresh, db, project, paths)


async def materialize(
    db: Session, project: Project, paths: list[str], *, file_only: bool = False
) -> list[FileState]:
    """Return a state per requested path, each lazy link fetched into the hub tier.

    A directory path expands to a state per file beneath it. While a run is live
    nothing is fetched and every path not on the hub is `live`. A tier blob gone
    from every source raises `BlobGoneError`, an unreachable cluster
    `UnavailableError`.
    """
    wanted = [normalize(p) for p in paths]
    await fill_for_paths(db, project, wanted)
    live = current_run_id(db, project)
    states = await asyncio.to_thread(
        _materialize, project, wanted, file_only=file_only, fetch=live is None
    )
    return states if live is None else _all_live(states, live)


async def materialize_file(db: Session, project: Project, path: str) -> FileState:
    """Return the state of one file, `missing` for a directory or no file."""
    wanted = normalize(path)
    states = await materialize(db, project, [wanted], file_only=True)
    return next((s for s in states if s.path == wanted), FileState(wanted, "missing"))
