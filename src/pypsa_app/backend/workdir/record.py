"""The app's write-side door to `datarecord`.

Write-side failures cross the door as `UnprocessableError` (`UnavailableError` when a
retry may
succeed), with user-facing messages that name no app-chosen path.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
import shutil
import threading
import uuid
from pathlib import Path, PurePosixPath
from typing import Any, Literal

import h5py
import netCDF4
import pandas as pd
import pypsa
from datarecord import Workspace
from datarecord.tools.base import UnsupportedRecordError
from datarecord.tools.pypsa import PyPSA
from pydantic import BaseModel, ValidationError

from pypsa_app.backend.errors import UnavailableError, UnprocessableError
from pypsa_app.backend.utils.hdf5 import HDF5_LOCK, require_self_contained
from pypsa_app.backend.utils.text import cut
from pypsa_app.backend.workdir.verified import private_copy
from runner.contentstore import stream_digest

logger = logging.getLogger(__name__)


# Ingest formats accepted anywhere in the app, in the rank order of sources sharing a
# record path.
SUPPORTED_SOURCE_SUFFIXES: tuple[str, ...] = (".nc",)

# Formats PyPSA writes that are not read, as a refusal names them.
REFUSED_SOURCE_FORMATS = {".h5": "HDF5", ".xlsx": "Excel"}

# A record sits next to its source with the source's suffix swapped for this one.
RECORD_SUFFIX = ".record"

MANIFEST_FILE = "manifest.json"
_STAMP_KEY = "pypsa_app"

# Publishing swaps directories by rename, and two conversions of one source can
# overlap in a single process (the local-mode task queue is a thread pool).
_publish_lock = threading.Lock()


_TRANSIENT_DETAIL = "the record could not be written"


def source_refusal(name: str) -> str:
    """Return the client-facing refusal of file `name`, whose suffix is not accepted.

    Only the base name of `name` is used.
    """
    path = PurePosixPath(PurePosixPath(name).name)
    suffix = path.suffix.lower()
    accepted = ", ".join(SUPPORTED_SOURCE_SUFFIXES)
    kind = REFUSED_SOURCE_FORMATS.get(suffix)
    if kind is None:
        return f"Only {accepted} files are accepted"
    source = path.with_suffix(suffix).name
    # PyPSA picks its reader by the suffix, and only in lower case.
    convert = "Convert it with: "
    if path.name != source:
        convert = f"Rename the file to {source}, then convert it with: "
    read, write = (
        json.dumps(n, ensure_ascii=False)
        for n in (source, path.with_suffix(".nc").name)
    )
    return (
        f"{kind} networks are not read, only {accepted} networks are accepted. "
        f"{convert}pypsa.Network({read}).export_to_netcdf({write})"
    )


def load_source_network(
    path: Path, *, display_name: str | None = None
) -> pypsa.Network:
    """Read an uploaded source file as a network.

    A file of another format, or one that keeps data in another file, is refused.
    """
    shown = display_name or path.name
    # HDF5 and Excel readers can run code or fill the memory, so no file picks one.
    suffix = (path.suffix or Path(shown).suffix).lower()
    if suffix not in SUPPORTED_SOURCE_SUFFIXES:
        raise UnprocessableError(source_refusal(shown))
    try:
        with private_copy(path, shown) as source, HDF5_LOCK:
            require_self_contained(source, shown)
            n = pypsa.Network()
            n.import_from_netcdf(source)
    except (UnavailableError, UnprocessableError):
        raise
    except Exception as exc:
        msg = f"{shown} could not be read as a network"
        raise UnprocessableError(msg) from exc
    return n


def _require_timestamp_snapshots(n: pypsa.Network) -> None:
    """Refuse a network whose snapshots are not datetimes, which datarecord stores."""
    snapshots = n.snapshots
    if isinstance(snapshots, pd.MultiIndex):
        snapshots = snapshots.get_level_values("timestep")
    if isinstance(snapshots, pd.DatetimeIndex):
        return
    # PyPSA's default is the single placeholder snapshot "now".
    found = (
        "the default placeholder"
        if list(snapshots) == ["now"]
        else f"of type {snapshots.dtype}"
    )
    msg = (
        "the record format needs timestamp snapshots; "
        f"this network's snapshots are {found}"
    )
    raise UnprocessableError(msg)


# datarecord declares each custom column as a schema name.
_SCHEMA_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
_NAME_BREAK = re.compile(r"[^A-Za-z0-9_]+")


def _conform_custom_columns(n: pypsa.Network) -> None:
    """Join the words of a custom static column's name with `_` where needed.

    That is where datarecord would refuse the name, as it does a link column
    called `energy to power ratio`.

    A name that still breaks the rule, or that another column or a component
    attribute holds, is left for datarecord to refuse.
    """
    for c in n.components:
        renames: dict[str, str] = {}
        for column in c.static.columns:
            if column in c.defaults.index or _SCHEMA_NAME.fullmatch(str(column)):
                continue
            name = _NAME_BREAK.sub("_", str(column)).strip("_")
            # An attribute that is only a series has no static column.
            taken = (
                name in c.static.columns
                or name in c.defaults.index
                or name in renames.values()
            )
            if _SCHEMA_NAME.fullmatch(name) and not taken:
                renames[column] = name
        if renames:
            c.static = c.static.rename(columns=renames)


def write_network_record(
    n: pypsa.Network, dest: Path, *, stamp: ConversionStamp | None = None
) -> None:
    """Persist `n` as a standalone record directory at `dest`, carrying `stamp`.

    Raises `FileExistsError` if `dest` exists, `UnprocessableError` if refused.
    """
    _require_timestamp_snapshots(n)
    _conform_custom_columns(n)
    ws = Workspace()
    try:
        record = PyPSA.to_datarecord(n, ws.con)
        meta: dict[str, Any] | None = (
            {_STAMP_KEY: stamp.model_dump()} if stamp else None
        )
        ws.write(record, uri=str(dest), meta=meta)
    except FileExistsError:
        raise
    except (UnsupportedRecordError, ValueError) as exc:
        raise UnprocessableError(str(exc)) from exc
    except OSError as exc:
        raise UnavailableError(_TRANSIENT_DETAIL) from exc
    except Exception as exc:
        msg = "the network could not be converted into a record"
        raise UnprocessableError(msg) from exc
    finally:
        ws.close()


# Bumped when the record a conversion writes changes shape, so older records convert
# again.
RECORD_FORMAT: int = 3

PYPSA_DEFAULT_NAME = "Unnamed Network"
"""The name PyPSA gives a network that was never named."""

NETWORK_NAME_MAX = 255


def network_name(name: str) -> str:
    """`name` cut to `NETWORK_NAME_MAX`, `""` for PyPSA's unnamed placeholder."""
    return "" if name == PYPSA_DEFAULT_NAME else cut(name, NETWORK_NAME_MAX)


class ConversionStamp(BaseModel):
    """What a conversion knows about its record, kept in the record's manifest."""

    format: int
    name: str
    origin: Literal["converted", "upload"]
    source_path: str | None = None
    source_size: int | None = None
    source_mtime_ns: int | None = None
    source_sha256: str | None = None
    run_id: str | None = None
    currency: str | None = None


def _read_manifest(record_dir: Path) -> dict[str, Any] | None:
    """Return the raw manifest JSON, `None` when absent or unreadable."""
    try:
        data = json.loads((record_dir / MANIFEST_FILE).read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _is_a3_manifest(manifest: dict[str, Any]) -> bool:
    schema = manifest.get("schema")
    meta = schema.get("meta") if isinstance(schema, dict) else None
    return isinstance(meta, dict) and meta.get("format") == "pypsa-parquet"


def is_record_dir(path: Path) -> bool:
    """Whether `path` is a PyPSA datarecord directory, by its manifest alone."""
    manifest = _read_manifest(path)
    return manifest is not None and _is_a3_manifest(manifest)


def read_stamp(record_dir: Path) -> ConversionStamp | None:
    """Return the record's `ConversionStamp`, `None` when absent.

    A present stamp failing validation reads as a bare `format=0` converted
    stamp, so the scan reconverts or sweeps it instead of treating it as a
    workflow record.
    """
    manifest = _read_manifest(record_dir)
    if manifest is None:
        return None
    meta = manifest.get("meta")
    raw = meta.get(_STAMP_KEY) if isinstance(meta, dict) else None
    if raw is None:
        return None
    try:
        return ConversionStamp.model_validate(raw)
    except ValidationError:
        return ConversionStamp(format=0, name="", origin="converted")


def record_version(record_dir: Path) -> str:
    """Return an opaque token that changes whenever the record is rewritten."""
    # A linked manifest points at a store file, all of which carry one mtime.
    return str((record_dir / MANIFEST_FILE).lstat().st_mtime_ns)


def convert_to_record(  # noqa: PLR0913
    source: Path,
    dest: Path,
    *,
    staging_root: Path,
    origin: Literal["converted", "upload"],
    source_path: str | None,
    run_id: uuid.UUID | None,
    display_name: str,
    replace: bool,
    currency: str | None,
    source_sha256: str | None = None,
) -> ConversionStamp:
    """Convert the network file `source` into a stamped record at `dest`.

    The record is published by rename.

    `staging_root` must share a filesystem with `dest`. An existing `dest` is a
    `FileExistsError`
    unless `replace`. An `OSError` is an `UnavailableError`, an unloadable source an
    `UnprocessableError`.

    Without `source_sha256` the source is hashed here, so the record stays current when
    a store link of another mtime replaces the file.
    """
    stat = source.stat()
    if source_sha256 is None:
        with source.open("rb") as stream:
            source_sha256 = stream_digest(stream)
    n = load_source_network(source, display_name=display_name)
    stamp = ConversionStamp(
        format=RECORD_FORMAT,
        name=network_name(n.name) or Path(display_name).stem,
        origin=origin,
        source_path=source_path,
        source_size=stat.st_size,
        source_mtime_ns=stat.st_mtime_ns,
        source_sha256=source_sha256,
        run_id=str(run_id) if run_id else None,
        currency=currency,
    )
    token = uuid.uuid4().hex
    staged = staging_root / token
    aside = staging_root / f"{token}.old"
    try:
        staging_root.mkdir(parents=True, exist_ok=True)
        write_network_record(n, staged, stamp=stamp)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with _publish_lock:
            if dest.exists():
                if not replace:
                    raise FileExistsError(dest)  # noqa: TRY301  # passed through below
                # Another process may have moved dest first: nothing to set aside.
                with contextlib.suppress(FileNotFoundError):
                    dest.rename(aside)
            try:
                staged.rename(dest)
            except OSError:
                if dest.exists():
                    if not replace:
                        # The caller picked a free name that was taken meanwhile.
                        raise FileExistsError(dest) from None
                    # Another process published between the check and the rename.
                    # Its record stands, and `aside` is dropped below.
                    return stamp
                if aside.exists():
                    aside.rename(dest)
                raise
    except FileExistsError:
        raise
    except OSError as exc:
        raise UnavailableError(_TRANSIENT_DETAIL) from exc
    finally:
        for leftover in (staged, aside):
            shutil.rmtree(leftover, ignore_errors=True)
    return stamp


def _has_network_attribute(path: Path) -> bool:
    with HDF5_LOCK:
        if h5py.is_hdf5(path):
            with h5py.File(path, "r") as f:
                return any(name.startswith("network_") for name in f.attrs)
        with netCDF4.Dataset(path) as ds:
            return any(name.startswith("network_") for name in ds.ncattrs())


def is_network_source(path: Path, name: str = "") -> bool:
    """Return whether `path` looks like a PyPSA network, from its header alone.

    Never raises, and opens no other file that `path` names. A network that does name
    one is still a source, as its conversion then says why it is refused. `name` gives
    the suffix of a content store file, which has none.
    """
    suffix = (path.suffix or Path(name).suffix).lower()
    if suffix not in SUPPORTED_SOURCE_SUFFIXES:
        return False
    try:
        return _has_network_attribute(path)
    except Exception:
        logger.debug("header of %s is not readable", path.name, exc_info=True)
        return False
