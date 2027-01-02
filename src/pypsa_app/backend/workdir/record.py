"""The app's write-side door to `datarecord`.

Write-side failures cross the door as `UnprocessableError` (`UnavailableError` when a
retry may
succeed), with user-facing messages that name no app-chosen path.
"""

from __future__ import annotations

import contextlib
import re
import tempfile
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd
import pypsa
from datarecord import Workspace
from datarecord.tools.base import UnsupportedRecordError
from datarecord.tools.pypsa import PyPSA

from pypsa_app.backend.errors import UnavailableError, UnprocessableError
from pypsa_app.backend.utils.hdf5 import HDF5_LOCK, require_self_contained
from pypsa_app.backend.workdir.manifest import (
    STAMP_KEY,
    SUPPORTED_SOURCE_SUFFIXES,
    TRANSIENT_DETAIL,
    ConversionStamp,
    source_refusal,
)
from pypsa_app.backend.workdir.verified import private_copy

# Limits of the DuckDB connection that writes a record.
WRITE_MEMORY = "1GB"
WRITE_THREADS = 2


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


def limited_workspace(spill: Path) -> Workspace:
    """Return a `Workspace` with limited memory and threads, spilling into `spill`."""
    ws = Workspace()
    quoted = str(spill).replace("'", "''")
    ws.con.execute(f"SET memory_limit='{WRITE_MEMORY}'")
    ws.con.execute(f"SET threads={WRITE_THREADS}")
    ws.con.execute(f"SET temp_directory='{quoted}'")
    return ws


def write_network_record(
    n: pypsa.Network,
    dest: Path,
    *,
    stamp: ConversionStamp | None = None,
    spill: Path | None = None,
) -> None:
    """Persist `n` as a standalone record directory at `dest`, carrying `stamp`.

    What does not fit in memory goes to `spill`, by default a temporary directory
    removed afterwards.

    Raises `FileExistsError` if `dest` exists, `UnprocessableError` if refused.
    """
    _require_timestamp_snapshots(n)
    _conform_custom_columns(n)
    try:
        with (
            (
                contextlib.nullcontext(spill)
                if spill
                else tempfile.TemporaryDirectory()
            ) as spill_dir,
            contextlib.closing(limited_workspace(Path(spill_dir))) as ws,
        ):
            record = PyPSA.to_datarecord(n, ws.con)
            meta: dict[str, Any] | None = (
                {STAMP_KEY: stamp.model_dump()} if stamp else None
            )
            ws.write(record, uri=str(dest), meta=meta)
    except FileExistsError:
        raise
    except (UnsupportedRecordError, ValueError) as exc:
        raise UnprocessableError(str(exc)) from exc
    except (OSError, duckdb.IOException) as exc:
        raise UnavailableError(TRANSIENT_DETAIL) from exc
    except duckdb.OutOfMemoryException as exc:
        # DuckDB names this setting when the spill, not the memory, has no room left.
        if "max_temp_directory_size" in str(exc):
            raise UnavailableError(TRANSIENT_DETAIL) from exc
        msg = "the network needs more memory to convert than the app allows"
        raise UnprocessableError(msg) from exc
    except Exception as exc:
        msg = "the network could not be converted into a record"
        raise UnprocessableError(msg) from exc
