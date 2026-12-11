"""What a chart definition is bound to, and the one version that keys its render.

`bind` names the paths (network ids or project-relative files) and versions them
without fetching. `materialize` brings them to local paths through the files door;
`materialize_now` does so for network records only.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from pypsa_app.backend.cache import get_cache_service
from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.schemas.chart_inputs import FileWindow, normalized_path
from pypsa_app.backend.services.charts.registry import binding_of
from pypsa_app.backend.services.networks.records import optional_network
from pypsa_app.backend.services.projects import files
from pypsa_app.backend.services.projects.workdir import workdir_file
from pypsa_app.backend.workdir.record import record_version
from pypsa_app.backend.workdir.tree import resolve_workdir_file
from runner.contentstore import is_digest, stream_digest

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from os import stat_result
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.charts import ChartDefinition
    from pypsa_app.backend.services.charts.source import Binds

__all__ = ["Bound", "bind", "bind_all", "materialize", "materialize_now"]

_MEMO_TTL = 7 * 24 * 3600

_Stamp = tuple[str, int, int, int, int]


@dataclass(frozen=True)
class Bound:
    """A definition's inputs: ordered paths, their version and local copies.

    `read` maps each file `bind` hashed by reading to its stamp and hash.
    """

    binds: Binds
    paths: tuple[str, ...]
    version: str
    locals: Mapping[str, Path] = field(default_factory=dict)
    read: Mapping[str, tuple[_Stamp, str]] = field(default_factory=dict)


def _combine(paths: Sequence[str], versions: Sequence[str]) -> str:
    pairs = [[p, v] for p, v in zip(paths, versions, strict=True)]
    return hashlib.sha256(json.dumps(pairs).encode()).hexdigest()


def _content_hash(local: Path) -> tuple[_Stamp | None, str]:
    """The stamp and sha256 of hub file `local`: store name, memo, else read.

    A store name needs no stat, so a lazy tier link binds without a fetch. The
    stamp is the stat taken before reading, so a write landing during or after
    the read leaves it stale and `materialize` re-hashes.
    """
    if is_digest(local.name):
        return None, local.name
    stamp = _of(local, local.stat())
    key = "filehash:" + ":".join(map(str, stamp))
    memo = get_cache_service()
    hit = memo.get(key)
    if isinstance(hit, str) and is_digest(hit):
        return stamp, hit
    with local.open("rb") as handle:
        digest = stream_digest(handle)
    memo.set(key, digest, ttl=_MEMO_TTL)
    return stamp, digest


def _of(local: Path, stat: stat_result) -> _Stamp:
    """Inode and ctime catch a replacement that keeps size and mtime: utime
    cannot set ctime, and unlink plus create changes it."""
    return (str(local), stat.st_size, stat.st_mtime_ns, stat.st_ino, stat.st_ctime_ns)


def _stamp(local: Path) -> _Stamp:
    return _of(local, local.stat())


def _hashes(locals_: Mapping[str, Path]) -> dict[str, tuple[_Stamp | None, str]]:
    return {path: _content_hash(local) for path, local in locals_.items()}


def _bind_records(project: Project, definition: ChartDefinition) -> Bound:
    paths = [PurePosixPath(p).as_posix() for p in getattr(definition, "networks", ())]
    records = [_record(project, path) for path in paths]
    if len(set(records)) != len(records):
        dup = next(
            path
            for path, record in zip(paths, records, strict=True)
            if records.count(record) > 1
        )
        msg = f"duplicate network {dup} in the chart's networks"
        raise UnprocessableError(msg)
    try:
        versions = [record_version(r) for r in records]
    except OSError as exc:
        msg = "Network not found"
        raise NotFoundError(msg) from exc
    return Bound("records", tuple(paths), _combine(paths, versions))


def _file_paths(definition: ChartDefinition) -> tuple[str, ...]:
    """`files` plus the window's file, normalized and deduped in order."""
    window = getattr(getattr(definition, "query", None), "window", None)
    paths = list(getattr(definition, "files", ()))
    if isinstance(window, FileWindow):
        paths.append(window.file)
    return tuple(dict.fromkeys(normalized_path(p) for p in paths))


def _bind_files(
    db: Session, project: Project, path_lists: Sequence[tuple[str, ...]]
) -> list[Bound]:
    """One `Bound` per path list, over one peek."""
    union = list(dict.fromkeys(p for paths in path_lists for p in paths))
    states = {s.path: s for s in files.peek(db, project, union)} if union else {}
    present = {
        p: resolve_workdir_file(project, p, fetch=False)
        for p in union
        if states[p].state == "present"
    }
    read_all = _hashes(present)
    out = []
    for paths in path_lists:
        versions = [read_all[p][1] if p in read_all else states[p].state for p in paths]
        read = {
            p: (stamp, read_all[p][1])
            for p in paths
            if p in read_all and (stamp := read_all[p][0]) is not None
        }
        out.append(Bound("files", paths, _combine(paths, versions), read=read))
    return out


def bind(db: Session, project: Project, definition: ChartDefinition) -> Bound:
    """The paths `definition` names and their version. Never fetches."""
    if binding_of(definition) == "records":
        return _bind_records(project, definition)
    [bound] = _bind_files(db, project, [_file_paths(definition)])
    return bound


def bind_all(
    db: Session, project: Project, definitions: Sequence[ChartDefinition]
) -> list[Bound | None]:
    """`bind` per definition, `None` where it refuses; file binds share one read."""
    out: list[Bound | None] = [None] * len(definitions)
    by_files: dict[int, tuple[str, ...]] = {}
    for i, definition in enumerate(definitions):
        if binding_of(definition) == "files":
            by_files[i] = _file_paths(definition)
            continue
        try:
            out[i] = _bind_records(project, definition)
        except (NotFoundError, UnprocessableError):
            out[i] = None
    bounds = _bind_files(db, project, list(by_files.values()))
    for i, bound in zip(by_files, bounds, strict=True):
        out[i] = bound
    return out


def _rekeyed(bound: Bound, locals_: Mapping[str, Path]) -> Bound:
    """Re-key by the bytes handed over, so a file replaced since `bind` cannot
    render under the old version. A file whose stamp `bind` saw is not re-read.
    """
    hashes = {
        p: bound.read[p][1]
        for p, local in locals_.items()
        if p in bound.read
        and not is_digest(local.name)
        and bound.read[p][0] == _stamp(local)
    }
    fresh = {p: local for p, local in locals_.items() if p not in hashes}
    hashes |= {p: digest for p, (_, digest) in _hashes(fresh).items()}
    version = _combine(bound.paths, [hashes[p] for p in bound.paths])
    return Bound(bound.binds, bound.paths, version, locals_)


async def materialize(db: Session, project: Project, bound: Bound) -> Bound:
    """`bound` with its local paths, fetching files through the door."""
    if bound.binds == "records":
        locals_ = {p: _record(project, p) for p in bound.paths}
        return Bound(bound.binds, bound.paths, bound.version, locals_)
    locals_ = {}
    for path in bound.paths:
        locals_[path] = await workdir_file(db, project, path)
    return await asyncio.to_thread(_rekeyed, bound, locals_)


def materialize_now(project: Project, bound: Bound) -> Bound:
    """`materialize` of a records bind; a file-bound one is a 422."""
    if bound.binds != "records":
        msg = "A file-bound chart draws input files, not networks"
        raise UnprocessableError(msg)
    locals_ = {p: _record(project, p) for p in bound.paths}
    return Bound(bound.binds, bound.paths, bound.version, locals_)


def _record(project: Project, path: str) -> Path:
    record = optional_network(project, path)
    if record is None:
        msg = f"Network {path} not found"
        raise NotFoundError(msg)
    return record
