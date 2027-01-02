"""What an input file holds, read cheaply so a chart can be drawn from it."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import numpy as np
from pydantic import TypeAdapter
from rasterio.enums import Interleaving, Resampling
from rasterio.warp import transform_bounds

from pypsa_app.backend.cache import DummyCacheService, get_cache_service
from pypsa_app.backend.errors import UnavailableError, UnprocessableError
from pypsa_app.backend.schemas.chart_inputs import (
    CoordRange,
    CsvColumn,
    CsvDescription,
    FileDescription,
    NetcdfDescription,
    NetcdfVariable,
    RasterDescription,
    RasterValue,
    VectorDescription,
)
from pypsa_app.backend.services.charts.inputs.kinds import (
    CSV,
    MAX_BLOCK_BYTES,
    NETCDF,
    RASTER,
    VECTOR,
)
from pypsa_app.backend.services.charts.inputs.readers import (
    numeric_columns,
    open_dataset,
    open_raster,
    raster_crs,
    read_frame,
    read_vector,
)
from pypsa_app.backend.services.projects.workdir import workdir_file
from pypsa_app.backend.services.store.digest import content_digest
from pypsa_app.backend.utils.text import cut
from pypsa_app.backend.workdir.verified import FileChangedError

if TYPE_CHECKING:
    from collections.abc import Callable

    import pandas as pd
    import rasterio
    import xarray as xr
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project

__all__ = ["describe_input", "describe_path", "described", "readable"]

logger = logging.getLogger(__name__)

ATTR_LIMIT = 200
MAX_COORD_BYTES = 64 * 1024 * 1024  # decompressed, above it no extent is read
SAMPLE_ROWS = 5
RASTER_VALUES = 64
RASTER_SAMPLE_PIXELS = 1_000_000
_SUFFIXES = NETCDF | RASTER | VECTOR | CSV
_UNSUPPORTED = "{!r} is not a NetCDF, GeoTIFF, GeoJSON or CSV file"
_MEMO_TTL = 7 * 24 * 3600
# Bump whenever a description changes, so old memoized ones are not served.
_MEMO_SALT = "3"
_DESCRIPTION: TypeAdapter[FileDescription] = TypeAdapter(FileDescription)
_DTYPES = {
    "i": "int",
    "u": "int",
    "f": "float",
    "b": "bool",
    "M": "datetime",
    "m": "timedelta",
}


def _extent(values: Any) -> tuple[float | str | None, float | str | None]:
    if values.size == 0:
        return None, None
    if values.dtype.kind == "m":  # a np.number subtype that float() refuses
        return str(values.min()), str(values.max())
    if np.issubdtype(values.dtype, np.number):
        return float(values.min()), float(values.max())
    if values.dtype.kind == "S":  # astype(str) decodes ASCII only
        values = np.char.decode(values, "utf-8", "replace")
    # numpy has no min/max for strings, only sort
    ordered = np.sort(values.astype(str), axis=None)
    return str(ordered[0]), str(ordered[-1])


def _label(var: xr.DataArray, key: str) -> str | None:
    value = var.attrs.get(key)
    return None if value is None else cut(value, ATTR_LIMIT)


def _coord_range(coord: xr.DataArray) -> CoordRange:
    lo, hi = (None, None)
    if coord.nbytes <= MAX_COORD_BYTES:
        lo, hi = _extent(coord.values)
    return CoordRange(size=int(coord.size), min=lo, max=hi)


def _netcdf(local: Path, shown: str) -> NetcdfDescription:
    with open_dataset(local, shown, indexes=False) as ds:
        return NetcdfDescription(
            variables=[
                NetcdfVariable(
                    name=str(name),
                    dims=[str(d) for d in var.dims],
                    shape=[int(n) for n in var.shape],
                    dtype=_DTYPES.get(var.dtype.kind, "str"),
                    long_name=_label(var, "long_name"),
                    units=_label(var, "units"),
                )
                for name, var in ds.data_vars.items()
            ],
            coords={str(name): _coord_range(c) for name, c in ds.coords.items()},
            attrs={str(k): cut(v, ATTR_LIMIT) for k, v in ds.attrs.items()},
        )


def _raster_values(src: rasterio.DatasetReader) -> tuple[list[RasterValue], bool]:
    """Return the most frequent values of band 1 from a read of about 1M pixels."""
    scale = max(1.0, (src.width * src.height / RASTER_SAMPLE_PIXELS) ** 0.5)
    shape = (max(1, int(src.height / scale)), max(1, int(src.width / scale)))
    band = src.read(1, out_shape=shape, masked=True, resampling=Resampling.nearest)
    found, counts = np.unique(band.compressed(), return_counts=True)
    order = np.argsort(-counts, kind="stable")
    values = [RasterValue(value=float(found[i]), count=int(counts[i])) for i in order]
    return values[:RASTER_VALUES], len(values) > RASTER_VALUES


def _block_bytes(src: rasterio.DatasetReader) -> int:
    """Return the decoded size of one block, of every band where they interleave."""
    height, width = src.block_shapes[0]
    bands = src.count if src.interleaving == Interleaving.pixel else 1
    return height * width * bands * np.dtype(src.dtypes[0]).itemsize


def _raster(local: Path, shown: str) -> RasterDescription:
    with open_raster(local, shown) as src:
        crs = raster_crs(src, shown)
        left, bottom, right, top = src.bounds
        integer = np.issubdtype(np.dtype(src.dtypes[0]), np.integer)
        block_bytes = _block_bytes(src)
        sampled = integer and block_bytes <= MAX_BLOCK_BYTES
        values, truncated = _raster_values(src) if sampled else (None, False)
        return RasterDescription(
            bands=src.count,
            dtype=src.dtypes[0],
            crs=crs.to_string(),
            width=src.width,
            height=src.height,
            pixel_size=(abs(src.transform.a), abs(src.transform.e)),
            bounds=(left, bottom, right, top),
            bbox=transform_bounds(crs, "EPSG:4326", left, bottom, right, top),
            nodata=src.nodata,
            block_bytes=block_bytes,
            values=values,
            values_truncated=truncated,
        )


def _vector(local: Path, shown: str) -> VectorDescription:
    features = read_vector(local, name=shown)
    bbox = None
    if len(features):
        west, south, east, north = (float(b) for b in features.total_bounds)
        bbox = (west, south, east, north)
    return VectorDescription(
        geometry_types=sorted({str(g) for g in features.geom_type.dropna()}),
        features=len(features),
        properties=[str(c) for c in features.columns if c != features.geometry.name],
        numeric=numeric_columns(features),
        bbox=bbox,
        crs=features.crs.to_string(),
    )


def _csv_column(column: pd.Series) -> CsvColumn:
    dtype = _DTYPES.get(column.dtype.kind, "str")
    found = CsvColumn(name=str(column.name), dtype=dtype)
    if dtype in ("int", "float"):
        numbers = column.to_numpy()
        numbers = numbers[np.isfinite(numbers)]
        if numbers.size:
            found.min, found.max = float(numbers.min()), float(numbers.max())
    return found


def _csv(local: Path, shown: str) -> CsvDescription:
    frame = read_frame(local, shown)
    sample = json.loads(cast("str", frame.head(SAMPLE_ROWS).to_json(orient="records")))
    return CsvDescription(
        columns=[_csv_column(column) for _, column in frame.items()],
        rows=len(frame),
        sample=sample,
    )


def describe_path(
    local: Path, suffix: str | None = None, name: str | None = None
) -> FileDescription:
    """Return the description of the file at `local`, its kind following the suffix.

    `name` is the workdir path a failure names, `local`'s name by default.
    """
    suffix = (suffix or local.suffix).lower()
    shown = name or local.name
    if suffix not in _SUFFIXES:
        raise UnprocessableError(_UNSUPPORTED.format(shown))
    try:
        if suffix in NETCDF:
            return _netcdf(local, shown)
        if suffix in RASTER:
            return _raster(local, shown)
        if suffix in VECTOR:
            return _vector(local, shown)
        return _csv(local, shown)
    except (UnavailableError, UnprocessableError):
        raise
    except Exception as exc:
        logger.warning("Describing a file failed", extra={"path": shown}, exc_info=True)
        msg = f"{shown} could not be read"
        raise UnprocessableError(msg) from exc


def described(local: Path, path: str) -> FileDescription:
    """`describe_path` of the project file `path` at `local`, memoized by content.

    A failure is not stored. Without a cache the file is not hashed.
    """
    suffix = Path(path).suffix.lower()
    memo = get_cache_service()
    if isinstance(memo, DummyCacheService):
        return describe_path(local, suffix, path)
    try:
        digest = content_digest(local)[1]
    except FileChangedError as exc:
        msg = f"{path} could not be read"
        raise UnprocessableError(msg) from exc
    key = f"filedesc:{_MEMO_SALT}:{digest}:{suffix}"
    if (hit := memo.get(key)) is not None:
        return _DESCRIPTION.validate_python(hit)
    description = describe_path(local, suffix, path)
    memo.set(key, description.model_dump(mode="json"), ttl=_MEMO_TTL)
    return description


def _short_names() -> Callable[[str], str]:
    """Return a name cutter for one file, stable per name and distinct across names."""
    shorts: dict[str, str] = {}
    taken: set[str] = set()
    # The last number used per shared prefix, so a clash does not count from 1 again.
    last: dict[str, int] = {}

    def short(full: str) -> str:
        if full not in shorts:
            prefix = full[: ATTR_LIMIT - 12]
            name, n = cut(full, ATTR_LIMIT), last.get(prefix, 1)
            while name in taken:
                n += 1
                suffix = f" ({n})"
                name = cut(full, ATTR_LIMIT - len(suffix)) + suffix
            last[prefix] = n
            shorts[full] = name
            taken.add(name)
        return shorts[full]

    return short


def readable(description: FileDescription) -> FileDescription:
    """Cut the long names and text of `description`, for a reader and not a query."""
    short = _short_names()

    def text(value: Any) -> Any:
        return cut(value, ATTR_LIMIT) if isinstance(value, str) else value

    update: dict[str, Any]
    match description:
        case NetcdfDescription():
            update = {
                "variables": [
                    v.model_copy(
                        update={
                            "name": short(v.name),
                            "dims": [short(d) for d in v.dims],
                        }
                    )
                    for v in description.variables
                ],
                "coords": {
                    short(name): c.model_copy(
                        update={"min": text(c.min), "max": text(c.max)}
                    )
                    for name, c in description.coords.items()
                },
                "attrs": {short(k): v for k, v in description.attrs.items()},
            }
        case VectorDescription():
            update = {
                "properties": [short(p) for p in description.properties],
                "numeric": [short(p) for p in description.numeric],
            }
        case CsvDescription():
            update = {
                "columns": [
                    c.model_copy(update={"name": short(c.name)})
                    for c in description.columns
                ],
                "sample": [
                    {short(k): text(v) for k, v in row.items()}
                    for row in description.sample
                ],
            }
        case RasterDescription():
            return description
    return description.model_copy(update=update)


async def describe_input(db: Session, project: Project, path: str) -> FileDescription:
    """Return the kind, structure and extent of the project file at `path`.

    The kind follows the suffix. Raises the door's `FileStateError` for a file the
    hub cannot serve.
    """
    suffix = Path(path).suffix.lower()
    if suffix not in _SUFFIXES:
        raise UnprocessableError(_UNSUPPORTED.format(path))
    local = await workdir_file(db, project, path)
    return readable(await asyncio.to_thread(describe_path, local, suffix, path))
