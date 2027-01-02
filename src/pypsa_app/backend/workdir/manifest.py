"""The names, the stamp and the manifest of a record.

Loads no network library.
"""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from pypsa_app.backend.utils.text import cut

# Ingest formats accepted anywhere in the app, in the rank order of sources sharing a
# record path.
SUPPORTED_SOURCE_SUFFIXES: tuple[str, ...] = (".nc",)

# Formats PyPSA writes that are not read, as a refusal names them.
REFUSED_SOURCE_FORMATS = {".h5": "HDF5", ".xlsx": "Excel"}

# A record sits next to its source with the source's suffix swapped for this one.
RECORD_SUFFIX = ".record"

MANIFEST_FILE = "manifest.json"
STAMP_KEY = "pypsa_app"

TRANSIENT_DETAIL = "the record could not be written"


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


class ConversionRequest(BaseModel):
    """What a conversion child is told, as one JSON line on its stdin."""

    source: Path
    display_name: str
    staged: Path
    scratch: Path
    # The child sets the name, which only the loaded network knows.
    stamp: ConversionStamp


# Where in its scratch directory a conversion child leaves its `ConversionResult`.
RESULT_FILE = "result.json"


class ConversionResult(BaseModel):
    """How a conversion child ended."""

    status: Literal["ok", "refused", "unavailable"]
    detail: str = ""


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
    raw = meta.get(STAMP_KEY) if isinstance(meta, dict) else None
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
