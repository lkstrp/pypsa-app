"""What a delivery has done to the project folder, kept in the run's folder.

Every access goes without following links and none creates the project folder.
"""

from __future__ import annotations

import contextlib
import json
import os
import stat
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.workdir.paths import IDENTITY_PATH, RUNS_DIR
from runner import APP_DIR
from runner.plugin.pypsa_app_snapshot import (
    NOT_THERE,
    hash_open,
    open_parent,
    open_regular,
)

if TYPE_CHECKING:
    from pathlib import Path

    from runner import Item

_JOURNAL = "delivery.json"
_DAY_NS = 24 * 3600 * 10**9


@dataclass
class Journal:
    """The outcome per path, the paths a write was started for, and whether it ended."""

    # `{outcome, kind, digest, target}` per path.
    done: dict[str, dict[str, Any]] = field(default_factory=dict)
    started: set[str] = field(default_factory=set)
    outside: int = 0
    finished: bool = False

    def paths(self, outcome: str) -> list[str]:
        return sorted(p for p, row in self.done.items() if row["outcome"] == outcome)


def _path(run_id: uuid.UUID) -> str:
    # The transfer's folder of the run, not the project's `runs/`.
    return f"{APP_DIR}/{RUNS_DIR}/{run_id}/{_JOURNAL}"


def read_journal(workdir: Path, run_id: uuid.UUID) -> Journal:
    journal = Journal()
    try:
        with (
            open_parent(workdir, _path(run_id)) as (folder, name),
            open_regular(name, dir_fd=folder) as file,
        ):
            lines = file.read().splitlines()
    except OSError as exc:
        if exc.errno not in NOT_THERE:
            raise
        return journal
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            # Cut off by a process that died while adding it.
            continue
        if "outside" in row:
            journal.outside = row["outside"]
            continue
        if "finished" in row:
            journal.finished = row["finished"]
            continue
        path = row.pop("path")
        if "outcome" in row:
            journal.done[path] = row
        elif row["started"]:
            journal.started.add(path)
        else:
            journal.started.discard(path)
    return journal


def finished_runs(workdir: Path) -> list[uuid.UUID]:
    """Return the runs whose delivery reached its end."""
    try:
        with open_parent(workdir, f"{APP_DIR}/{RUNS_DIR}/x") as (runs, _):
            names = os.listdir(runs)  # noqa: PTH208 an fd, not a path
    except OSError as exc:
        if exc.errno not in NOT_THERE:
            raise
        return []
    finished = []
    for name in names:
        try:
            run_id = uuid.UUID(name)
        except ValueError:
            continue
        if read_journal(workdir, run_id).finished:
            finished.append(run_id)
    return finished


def add_to_journal(workdir: Path, run_id: uuid.UUID, **row: Any) -> None:
    """Append `row`, an `outside`, a `finished` or a `path` with its state."""
    # The leading newline keeps a cut line from taking this one with it.
    data = f"\n{json.dumps(row)}".encode()
    with open_parent(workdir, _path(run_id), create=True) as (folder, name):
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(name, flags, 0o600, dir_fd=folder), "ab") as file:
            file.write(data)


def drop_journal(workdir: Path, run_id: uuid.UUID) -> None:
    """Remove the journal, and the run's folder if that leaves it empty."""
    try:
        with (
            open_parent(workdir, _path(run_id)) as (folder, name),
            contextlib.suppress(FileNotFoundError),
        ):
            os.unlink(name, dir_fd=folder)
        run = _path(run_id).removesuffix(f"/{_JOURNAL}")
        with (
            open_parent(workdir, run) as (runs, name),
            contextlib.suppress(OSError),
        ):
            os.rmdir(name, dir_fd=runs)
    except OSError as exc:
        if exc.errno not in NOT_THERE:
            raise


def holds(
    workdir: Path, path: str, kind: str, digest: str | None, target: str | None
) -> bool:
    """Whether `workdir/path` is the file or link described."""
    try:
        with open_parent(workdir, path) as (folder, name):
            if kind == "link":
                st = os.stat(name, dir_fd=folder, follow_symlinks=False)
                return stat.S_ISLNK(st.st_mode) and (
                    os.readlink(name, dir_fd=folder) == target
                )
            with open_regular(name, dir_fd=folder) as file:
                return hash_open(file) == digest
    except OSError as exc:
        if exc.errno not in NOT_THERE:
            raise
        return False


def _unwritten_ns(item: Item) -> int:
    return item.mtime_ns - _DAY_NS


def mark_unwritten(workdir: Path, staged: Path, item: Item) -> None:
    """Give the staged file a time that only a write into the folder replaces."""
    try:
        with open_parent(workdir, staged.relative_to(workdir).as_posix()) as at:
            folder, name = at
            ns = (_unwritten_ns(item), _unwritten_ns(item))
            os.utime(name, ns=ns, dir_fd=folder, follow_symlinks=False)
    except OSError as exc:
        if exc.errno not in NOT_THERE:
            raise


def is_unwritten(workdir: Path, staged: Path, item: Item) -> bool:
    """Whether no write of the staged file has begun since `mark_unwritten`."""
    try:
        with open_parent(workdir, staged.relative_to(workdir).as_posix()) as at:
            folder, name = at
            st = os.stat(name, dir_fd=folder, follow_symlinks=False)
    except OSError as exc:
        if exc.errno not in NOT_THERE:
            raise
        return False
    # Whole seconds, as not every file system keeps more.
    return st.st_mtime_ns // 10**9 == _unwritten_ns(item) // 10**9


def read_folder_identity(workdir: Path) -> uuid.UUID | None:
    """`read_project_identity` without following a link below `workdir`."""
    try:
        with (
            open_parent(workdir, IDENTITY_PATH) as (folder, name),
            open_regular(name, dir_fd=folder) as file,
        ):
            return uuid.UUID(str(json.load(file)["project_id"]))
    except OSError as exc:
        if exc.errno not in NOT_THERE:
            raise
        return None
    except (ValueError, KeyError, TypeError):
        return None
