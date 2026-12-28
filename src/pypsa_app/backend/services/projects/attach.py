"""Bring a registered run's files into a project as clones of the instance's copy.

The instance keeps the solved files of registered runs in one folder per model
(`settings.registered_runs_path`), laid out as the model checkout. A project
reads only its own directory, so a run it wants is cloned in at the same
relative paths: each solved network with its converted record, and the input
files worth drawing. On a filesystem that shares extents a clone takes no space.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import shutil
import uuid
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

import yaml

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.networks.scan import queue_record_conversion
from pypsa_app.backend.services.projects.workdir import (
    read_workdir_file,
    write_workdir_file,
)
from pypsa_app.backend.services.runs.live import require_workdir_writable
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.networks import conversion_staging_root, record_rel_for
from pypsa_app.backend.workdir.paths import (
    has_workflow,
    not_ready_error,
    project_dir,
)
from pypsa_app.backend.workdir.tree import resolve_visible

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.services.access.policy import Access

__all__ = ["Attached", "SolvedFile", "attach_registered_run", "clone_file"]

# linux/fs.h FICLONE: share the source's extents with the destination.
_FICLONE = 0x40049409
_READ_ONLY = 0o444


@dataclass(frozen=True)
class SolvedFile:
    """One solved file of a run: its path in the model checkout and its size."""

    path: str
    size: int


@dataclass
class Attached:
    """What one attach placed, by path relative to the project."""

    networks: list[str] = field(default_factory=list)
    unconverted: list[str] = field(default_factory=list)
    input_files: list[str] = field(default_factory=list)
    missing_inputs: list[str] = field(default_factory=list)
    already_there: list[str] = field(default_factory=list)
    config_file: str | None = None


def clone_file(source: Path, dest: Path, *, keep_mtime: bool = False) -> None:
    """Write `dest` as a clone of `source`, or as a copy where extents cannot be shared.

    With `keep_mtime` the copy carries the source's modification time to the
    nanosecond, which is what a record's stamp is checked against.
    """
    with source.open("rb") as src, dest.open("wb") as dst:
        try:
            fcntl.ioctl(dst.fileno(), _FICLONE, src.fileno())
        except OSError:
            shutil.copyfileobj(src, dst)
    if keep_mtime:
        stat = source.stat()
        os.utime(dest, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    dest.chmod(_READ_ONLY)


def _raise(e: OSError) -> None:
    raise e


def _clone_tree(source: Path, dest: Path) -> None:
    # An unreadable subfolder raises, so an incomplete record is never published.
    for folder, _dirs, names in os.walk(source, onerror=_raise):
        target = dest / Path(folder).relative_to(source)
        target.mkdir(parents=True, exist_ok=True)
        for name in names:
            clone_file(Path(folder) / name, target / name)


def _checked(rel: str) -> PurePosixPath:
    """`rel` as a plain path inside a checkout: relative, no `..`, no dot segment."""
    path = PurePosixPath(rel)
    if path.is_absolute() or any(p == ".." or p.startswith(".") for p in path.parts):
        msg = f"{rel!r} is not a path inside the model checkout"
        raise UnprocessableError(msg)
    return path


def _shared_root(model: str) -> Path:
    runs = settings.registered_runs_path
    root = None if runs is None else runs / model
    if root is None or not root.is_dir():
        msg = f"This instance holds no registered runs of {model}"
        raise NotFoundError(msg)
    return root


def _place(project: Project, staged: Path, rel: str) -> bool:
    """Publish `staged` at `rel`, false when a file got there first.

    The destination goes through the workdir guard, so a parent linked out of
    the project is refused. The checkout entry is written, never the target of a
    link already there. A file is hard-linked in, which never replaces one a
    concurrent write placed.
    """
    # The guard vets the resolved parent, but returns a link's target for a leaf
    # into the store or cache, so the entry is rebuilt from the parent.
    resolve_visible(project, rel, must_exist=False, fetch=False)
    dest = (project_dir(project) / rel).parent.resolve() / PurePosixPath(rel).name
    dest.parent.mkdir(parents=True, exist_ok=True)
    if staged.is_dir():
        if os.path.lexists(dest):
            return False
        staged.rename(dest)
        return True
    try:
        os.link(staged, dest)
    except FileExistsError:
        return False
    finally:
        staged.unlink()
    return True


def _attach_network(
    project: Project,
    shared: Path,
    workdir: Path,
    staging: Path,
    file: SolvedFile,
    out: Attached,
) -> None:
    rel = _checked(file.path)
    source, dest = shared / rel, workdir / rel
    if dest.exists():
        if dest.stat().st_size != file.size:
            msg = f"{file.path} is in the project with another size than the run's"
            raise UnprocessableError(msg)
        out.already_there.append(file.path)
        return
    if not source.is_file() or source.stat().st_size != file.size:
        msg = f"The instance's copy of {file.path} is missing or not the run's file"
        raise NotFoundError(msg)
    record_rel = record_rel_for(file.path)
    record = shared / record_rel
    # Both are staged before either is published, so the orphan sweep never sees
    # the record without its source for long. The record goes in first, so a scan
    # between the two never finds the source alone and converts it again.
    clone_file(source, staging / "source", keep_mtime=True)
    if (workdir / record_rel).exists():
        out.networks.append(record_rel)
    elif record.is_dir():
        _clone_tree(record, staging / "record")
        _place(project, staging / "record", record_rel)
        out.networks.append(record_rel)
    else:
        out.unconverted.append(file.path)
    if not _place(project, staging / "source", file.path):
        out.already_there.append(file.path)


def _attach_inputs(
    project: Project,
    shared: Path,
    workdir: Path,
    staging: Path,
    patterns: Sequence[str],
    out: Attached,
) -> None:
    for pattern in patterns:
        _checked(pattern)
        found = sorted(p for p in shared.glob(pattern) if p.is_file())
        if not found:
            out.missing_inputs.append(pattern)
        for source in found:
            rel = source.relative_to(shared).as_posix()
            dest = workdir / rel
            if dest.exists():
                if rel not in out.input_files:
                    out.already_there.append(rel)
                continue
            clone_file(source, staging / "input", keep_mtime=True)
            if _place(project, staging / "input", rel):
                out.input_files.append(rel)
            else:
                out.already_there.append(rel)


def _write_reference_config(
    db: Session,
    access: Access,
    name: str,
    config: Mapping[str, Any],
    turn_id: uuid.UUID | None,
) -> str:
    """Write the run's config under `config/reference/` and return its path."""
    rel = f"config/reference/{name}.yaml"
    text = yaml.safe_dump(dict(config), sort_keys=False)
    data = text.encode()
    # An unchanged file is left alone, so a second attach records no write.
    with contextlib.suppress(NotFoundError):
        if read_workdir_file(access.project, rel, len(data) + 1) == data:
            return rel
    write_workdir_file(db, access, rel, text, turn_id=turn_id)
    return rel


def attach_registered_run(
    db: Session,
    access: Access,
    model: str,
    files: Sequence[SolvedFile],
    input_patterns: Sequence[str] = (),
    reference: tuple[str, Mapping[str, Any]] | None = None,
    turn_id: uuid.UUID | None = None,
) -> Attached:
    """Clone a registered run's solved files, records and input files into the project.

    `files` are the run's solved files and `input_patterns` globs of its input
    files, both relative to the model checkout. A solved file must be the
    instance's copy at the stated size; one the project already holds at that
    size is left alone. A record that comes along is current, since the source
    keeps its modification time, so nothing is converted. Input files that the
    instance does not hold are reported, not refused. `reference` is the run's
    name and the config it was solved with: it is written to
    `config/reference/<name>.yaml`, the file a run of the same setup starts from,
    as a write of the reply `turn_id`.
    """
    require(access, ProjectRole.EDITOR)
    project = access.project
    require_workdir_writable(db, project)
    if not has_workflow(project):
        raise not_ready_error(project)
    shared = _shared_root(model)
    workdir = project_dir(project).resolve()
    staging = conversion_staging_root(project) / uuid.uuid4().hex
    out = Attached()
    try:
        staging.mkdir(parents=True)
        for file in files:
            _attach_network(project, shared, workdir, staging, file, out)
        _attach_inputs(project, shared, workdir, staging, input_patterns, out)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    # Always scanned, so a retry still queues a file an earlier attempt placed
    # and a stale record already there is caught. The scan opens a job only when due.
    if files:
        queue_record_conversion(db, project)
    # Last, so a refused write does not keep the placed files from converting.
    if reference is not None:
        out.config_file = _write_reference_config(db, access, *reference, turn_id)
    return out
