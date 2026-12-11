"""The door to a project's files: the hub tree, whose lazy links fetch on open.

`index` lists the hub tree, `peek` states paths without fetching, `materialize`
fetches each lazy link a path names into the hub tier.
"""

from __future__ import annotations

import asyncio
import posixpath
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal

from pypsa_app.backend.errors import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from pypsa_app.backend.services.projects.file_state import FileState
from pypsa_app.backend.services.runs.live import current_run_id, live_run
from pypsa_app.backend.workdir.tree import (
    is_lazy_link,
    list_workdir,
    resolve_visible,
    resolve_workdir_file,
    visible_stat,
    walk_visible,
)

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project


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


def raise_unless_servable(state: FileState) -> None:
    """Raise the error for a state the hub cannot serve."""
    if state.state == "present":
        return
    cls, detail = STATE_ERRORS[state.state]
    err = cls(f"{detail}: {state.path}")
    err.file_state = state
    raise err


@dataclass(frozen=True)
class DoorEntry:
    name: str
    path: str
    kind: Literal["dir", "file"]
    size: int | None


@dataclass(frozen=True)
class DoorListing:
    path: str
    entries: list[DoorEntry]
    stale: bool
    run_id: str | None


def normalize(path: str) -> str:
    normalized = posixpath.normpath(path)
    return "" if normalized == "." else normalized


def is_beneath(path: str, parent: str) -> bool:
    return parent == "" or path.startswith(parent + "/")


def index(db: Session, project: Project, dir: str) -> DoorListing:  # noqa: A002
    """The children of `dir` in the hub tree, a lazy link a file with its row size."""
    here = normalize(dir)
    hub = list_workdir(project, here)
    live = live_run(db, project)
    return DoorListing(
        path=here,
        entries=[DoorEntry(e.name, e.path, e.kind, e.size) for e in hub],
        stale=live is not None,
        run_id=str(live.id) if live else None,
    )


def _lookup(project: Project, path: str) -> Path | None:
    """The hub target of `path` without fetching, None when there is none."""
    try:
        return resolve_visible(project, path, must_exist=True, fetch=False)
    except (NotFoundError, ForbiddenError):
        return None


def _states(
    project: Project, path: str, *, file_only: bool, fetch: bool
) -> list[FileState]:
    """The `present` states of a path, the file or each file under a directory.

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
        return [FileState(path, "present", size=visible_stat(project, path, hub)[0])]
    if file_only or not hub.is_dir():
        return [FileState(path, "missing")]
    listed = walk_visible(project, path, fetch=fetch)
    if not listed:
        return [FileState(path, "present")]
    out = []
    for rel, target in listed:
        child = posixpath.join(path, rel)
        out.append(
            FileState(child, "present", size=visible_stat(project, child, target)[0])
        )
    return out


def _all_live(states: list[FileState], run_id: str) -> list[FileState]:
    """The states with every path not on the hub turned into `live`, once each."""
    out: list[FileState] = []
    seen: set[str] = set()
    for state in states:
        if state.state == "present":
            out.append(state)
        elif state.path not in seen:
            seen.add(state.path)
            out.append(FileState(state.path, "live", run_id=run_id))
    return out


def _stamped(project: Project, state: FileState) -> FileState:
    """A `present` state with the hub file's mtime."""
    if state.state != "present":
        return state
    hub = _lookup(project, state.path)
    try:
        mtime_ns = (
            visible_stat(project, state.path, hub)[1] if hub is not None else None
        )
    except FileNotFoundError:
        return FileState(state.path, "missing")
    return replace(state, mtime_ns=mtime_ns)


def peek(db: Session, project: Project, paths: list[str]) -> list[FileState]:
    """A state per path without fetching.

    Each path is a single file. A hub file, a lazy link included, is `present` (with
    size and `mtime_ns`); under a live run every other path is `live`; anything else
    is `missing`.
    """
    planned = [
        s
        for p in paths
        for s in _states(project, normalize(p), file_only=True, fetch=False)
    ]
    live = current_run_id(db, project)
    if live is not None:
        planned = _all_live(planned, live)
    return [_stamped(project, s) for s in planned]


def _materialize(
    project: Project, wanted: list[str], *, file_only: bool, fetch: bool
) -> list[FileState]:
    return [
        s
        for path in wanted
        for s in _states(project, path, file_only=file_only, fetch=fetch)
    ]


async def materialize(
    db: Session, project: Project, paths: list[str], *, file_only: bool = False
) -> list[FileState]:
    """A state per requested path, each lazy link fetched into the hub tier.

    A directory path expands to a state per file beneath it. While a run is live
    lazy links are still fetched and only a path not on the hub is `live`. A tier
    blob gone from every source raises `BlobGoneError`, an unreachable cluster
    `UnavailableError`.
    """
    wanted = [normalize(p) for p in paths]
    live = current_run_id(db, project)
    states = await asyncio.to_thread(
        _materialize, project, wanted, file_only=file_only, fetch=True
    )
    return states if live is None else _all_live(states, live)


async def materialize_file(db: Session, project: Project, path: str) -> FileState:
    """The state of one file, `missing` for a directory or no file."""
    wanted = normalize(path)
    states = await materialize(db, project, [wanted], file_only=True)
    return next((s for s in states if s.path == wanted), FileState(wanted, "missing"))
