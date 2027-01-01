"""Opening a stored network record for lazy reads.

Networks are stored as datarecord parquet directories in the format PyPSA itself
owns. This is the read side's only door to `datarecord`. It refuses a malformed
record as a `RecordReadError`, never as whatever datarecord, duckdb or
narwhals raise underneath.

Each call opens its own in-memory DuckDB workspace, and `recordstats.cache` decides
how long it lives. The record keeps its workspace alive, so only the record is held.
"""

from __future__ import annotations

import json
import re
import weakref
from contextlib import contextmanager
from functools import cache
from typing import TYPE_CHECKING, Any

import duckdb
import pypsa
from datarecord import Record, Workspace
from datarecord.tools.pypsa import PyPSA
from pypsa.components.types import all_components

from recordstats.confine import require_plain_file_names
from recordstats.errors import CorruptRecordError, RecordReadError
from recordstats.limits import READ_MEMORY, READ_THREADS
from recordstats.pin import pin_record

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

    from recordstats.pin import PinnedView

# A column such as `p1` or `efficiency2`: a per-port stem and its port.
_PORT_SUFFIX = re.compile(r"(.+?)(\d+)")

# `enable_external_access` stays on, as datarecord builds its tables from Python
# objects that DuckDB cannot scan without it. The record's pinned view keeps its files
# from leading elsewhere.
_LOCKDOWN = (
    "SET disabled_filesystems='HTTPFileSystem,S3FileSystem,HuggingFaceFileSystem'",
    "SET autoinstall_known_extensions=false",
    "SET autoload_known_extensions=false",
    "SET lock_configuration=true",
)

# Each open workspace's pinned view, removed on close or with the workspace.
_unpin: weakref.WeakKeyDictionary[Workspace, weakref.finalize] = (
    weakref.WeakKeyDictionary()
)

# The links to store files that were not there yet, by the open workspace lacking them.
_missing: weakref.WeakKeyDictionary[Workspace, list[Path]] = weakref.WeakKeyDictionary()

_ONE_PORT = frozenset({"controllable_one_port", "passive_one_port"})


def read_error(
    exc: Exception, msg: str, kind: type[RecordReadError] = RecordReadError
) -> RecordReadError:
    """Return the `kind` saying `msg` for the read that failed with `exc`.

    Running out of memory says nothing about the record, so it gets its own message.
    """
    if isinstance(exc, duckdb.OutOfMemoryException):
        msg = "this needs more memory than the app gives one network"
        return RecordReadError(msg)
    return kind(msg)


@contextmanager
def corrupt(fact: str) -> Generator[None]:
    """Translate a DuckDB failure on a malformed record into `CorruptRecordError`.

    `fact` names the record fact that could not be read; the DuckDB message
    stays on the cause chain, since it can carry file paths.
    """
    try:
        yield
    except duckdb.Error as exc:
        msg = f"the stored record is malformed: {fact} could not be read"
        raise read_error(exc, msg, CorruptRecordError) from exc


def _limit(workspace: Workspace, pinned: PinnedView) -> None:
    """Bound what the workspace's connection may use, before it is locked."""
    con = workspace.con
    spill = str(pinned.spill).replace("'", "''")
    con.execute(f"SET memory_limit='{READ_MEMORY}'")
    con.execute(f"SET threads=least({READ_THREADS}, current_setting('threads'))")
    con.execute(f"SET temp_directory='{spill}'")


def _as_dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def open_datarecord(path: Path) -> Record:
    """Return the record at `path`. No file is scanned until a frame is looked up.

    Raises `CorruptRecordError` for a record without PyPSA's `schema.meta.attributes`.
    The raw manifest is read first, so that case is told apart from a schema error.
    A record that points at files outside itself and the link roots is corrupt too.
    The record is read through a pinned view, so a file swapped in later is not read.
    The record keeps its workspace alive, so the caller holds the record alone and
    ends it with `close_datarecord`.
    """
    pinned = pin_record(path)
    view = pinned.path
    try:
        _check_manifest(view / "manifest.json")
        workspace = Workspace()
    except BaseException:
        pinned.remove()
        raise
    _unpin[workspace] = weakref.finalize(workspace, pinned.remove)
    _missing[workspace] = pinned.missing
    try:
        _limit(workspace, pinned)
        for statement in _LOCKDOWN:
            workspace.con.execute(statement)
        return workspace.at(str(view))
    except BaseException:
        _close(workspace)
        raise


def missing_files(record: Record) -> list[Path]:
    """Return the links to store files that were not there when `record` was opened."""
    return _missing[record.workspace]


def _check_manifest(manifest: Path) -> None:
    if not manifest.is_file():
        return
    try:
        doc = json.loads(manifest.read_text())
    except (ValueError, OSError) as exc:
        msg = "the stored record is malformed: its manifest could not be read"
        raise CorruptRecordError(msg) from exc
    body = _as_dict(doc)
    require_plain_file_names(_as_dict(body.get("files")))
    meta = _as_dict(_as_dict(body.get("schema")).get("meta"))
    if "attributes" not in meta:
        msg = "the stored record is malformed: its manifest has no attributes"
        raise CorruptRecordError(msg)


def _close(workspace: Workspace) -> None:
    try:
        workspace.close()
    finally:
        if (unpin := _unpin.pop(workspace, None)) is not None:
            unpin()


def close_datarecord(record: Record) -> None:
    """Close the record's workspace and remove its pinned view."""
    _close(record.workspace)


def load_network(path: Path) -> pypsa.Network:
    """Materialise the whole record at `path` as a `pypsa.Network`."""
    record = open_datarecord(path)
    try:
        return PyPSA.build(record)
    except Exception as exc:
        msg = "the stored network could not be read"
        raise read_error(exc, msg, CorruptRecordError) from exc
    finally:
        close_datarecord(record)


# -- PyPSA's port naming, mirrored from datarecord's pypsa tool -------------------


class _PortTable:
    """How PyPSA names one type's per-port columns, read from its bare registry."""

    def __init__(self, c: pypsa.Components) -> None:
        registered = frozenset(c.defaults.index)
        suffixed = [
            m.groups() for attr in registered if (m := _PORT_SUFFIX.fullmatch(attr))
        ]
        declared = frozenset(int(p) for stem, p in suffixed if stem == "bus")
        self.one_port = c.category in _ONE_PORT
        self.ports = frozenset({0}) if self.one_port else declared
        # Only Link and Process take ports beyond the declared ones.
        unsuffixed = getattr(type(c), "_unsuffixed_attrs", None)
        self.extends = unsuffixed is not None
        self.unsuffixed = frozenset(unsuffixed or ())
        self.stems = self.unsuffixed | {
            stem for stem, p in suffixed if int(p) in declared
        }

    def takes(self, port: int) -> bool:
        """Whether the type attaches at `port`."""
        return self.extends or port in self.ports

    def column(self, stem: str, port: int) -> str:
        """PyPSA's name for `stem` at `port`: `p`, `p1`, `efficiency`, `efficiency2`."""
        if self.one_port or (port == 1 and stem in self.unsuffixed):
            return stem
        return f"{stem}{port}"


@cache
def _tables() -> dict[str, _PortTable]:
    n = pypsa.Network()
    return {
        ct.name: _PortTable(n.components[ct.name]) for ct in all_components.values()
    }


@cache
def _per_port_stems() -> frozenset[str]:
    """Every attribute stem some PyPSA type carries once per port."""
    return frozenset().union(*(t.stems for t in _tables().values()))


def port_columns(c: pypsa.Components) -> dict[str, tuple[str, int]]:
    """`c`'s per-port pypsa columns, each as `(record stem, port)`.

    Port 0 is a one-port type's `bus` or a branch's `bus0`, 1 is `bus1`. A Link's
    `efficiency` is port 1 and `efficiencyN` port N.
    """
    table = _tables()[c.name]
    registered = c.defaults.index
    ports = [p for p in (int(p or 0) for p in c.ports) if table.takes(p)]
    return {
        name: (stem, port)
        for stem in sorted(_per_port_stems())
        for port in ports
        if (name := table.column(stem, port)) in registered
    }


# Mirrors datarecord's `_INTERNAL_RESULTS`: a port-less `p` is a Link's or
# Process's internal flow, which the record cannot store as `p`.
_INTERNAL_RESULTS = {"p": "p_internal"}


def record_name(ctype: str, column: str) -> tuple[str, int | None]:
    """Return the record attribute and port of pypsa `column`.

    The result is `(column, None)` if no port.
    """
    table = _tables()[ctype]
    stems = _per_port_stems()
    if table.one_port and column in stems:
        return column, 0
    if (m := _PORT_SUFFIX.fullmatch(column)) and m.group(1) in stems:
        port = int(m.group(2))
        if table.takes(port) and not table.one_port:
            return m.group(1), port
    if column in table.unsuffixed and not table.one_port:
        return column, 1
    return _INTERNAL_RESULTS.get(column, column), None
