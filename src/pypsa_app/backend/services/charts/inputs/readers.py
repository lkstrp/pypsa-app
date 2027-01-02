"""Readers of a run's input files: NetCDF, vector files and CSV tables."""

from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Literal

import geopandas as gpd
import pandas as pd
import rasterio
import rasterio.crs  # ty: ignore[import-not-found]
import rasterio.errors
import shapely
import xarray as xr

from pypsa_app.backend.errors import UnavailableError, UnprocessableError
from pypsa_app.backend.services.charts.inputs.kinds import COORDINATE_PAIRS
from pypsa_app.backend.utils.hdf5 import HDF5_LOCK, require_self_contained
from pypsa_app.backend.utils.text import cut, cut_list
from pypsa_app.backend.workdir.verified import open_verified, private_copy

if TYPE_CHECKING:
    from collections.abc import Generator, Iterable, Mapping

    from pypsa_app.backend.schemas.chart_inputs import Filters, Reduction

__all__ = [
    "NAME_CHARS",
    "apply_filters",
    "local_path",
    "need",
    "numeric_columns",
    "open_dataset",
    "open_raster",
    "raster_crs",
    "read_frame",
    "read_vector",
    "reduce_dim",
    "shown_names",
]

# The most names of a file a refusal lists, and the longest it quotes.
_NAMES_SHOWN = 50
NAME_CHARS = 200

_WKT_COLUMNS = ("wkt", "geometry")

_Compression = Literal["tar", "gzip", "bz2", "zip", "xz", "zstd"]
# pandas infers no compression from an open handle. The tar endings come first.
_CSV_COMPRESSION: tuple[tuple[str, _Compression], ...] = (
    (".tar", "tar"),
    (".tar.gz", "tar"),
    (".tar.bz2", "tar"),
    (".tar.xz", "tar"),
    (".gz", "gzip"),
    (".bz2", "bz2"),
    (".zip", "zip"),
    (".xz", "xz"),
    (".zst", "zstd"),
)

# The GeoTIFF tags, by domain, whose value GDAL opens as a file or URL.
_RASTER_REFERENCES = (
    ("OVERVIEWS", frozenset({"OVERVIEW_FILE"}), "an overview file"),
    ("GEOLOCATION", frozenset({"X_DATASET", "Y_DATASET"}), "a geolocation dataset"),
)

# The GeoJSON `crs` types that GDAL reads without a fetch.
_INLINE_CRS_TYPES = frozenset({"name", "epsg", "ogc"})


def local_path(locals_: Mapping[str, Path], file: str) -> Path:
    """Return the resolved path of the project-relative `file`."""
    key = PurePosixPath(file).as_posix()
    try:
        return locals_[key]
    except KeyError:
        msg = f"file {file!r} was not resolved for this chart"
        raise UnprocessableError(msg) from None


@contextmanager
def open_dataset(
    path: Path, name: str | None = None, *, indexes: bool = True
) -> Generator[xr.Dataset]:
    """Return the NetCDF file at `path`, opened lazily under the HDF5 lock.

    `name` is the workdir path a failure names, as `path` may be a store copy
    named by its hash. Select and `.load()` what is needed inside the block: the
    lock is held and the file open until it exits. Building the indexes reads
    every dimension coordinate; `indexes=False` reads none. A file that keeps
    data in another file is refused.
    """
    shown = name or path.name
    with private_copy(path, shown, keep=True) as source, HDF5_LOCK:
        require_self_contained(source, shown)
        try:
            ds = xr.open_dataset(source, create_default_indexes=indexes)
        except Exception as exc:
            msg = f"{shown} could not be read as a NetCDF file"
            raise UnprocessableError(msg) from exc
        with ds:
            yield ds


@contextmanager
def open_raster(
    path: Path, name: str | None = None
) -> Generator[rasterio.DatasetReader]:
    """Return the GeoTIFF at `path`, open for the block; `name` as for `open_dataset`.

    The driver is pinned to GTiff so a file cannot pull in other files, as a VRT
    saved under a .tif name would. Sibling files (.ovr, .msk, .aux.xml) are
    hidden from GDAL for the whole block, as a sidecar overview opens with any
    driver and is read on every decimated read. A file whose tags name another
    file is refused, as GDAL opens that one with any driver too.
    """
    shown = name or path.name
    with (
        private_copy(path, shown, keep=True) as source,
        rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR"),
    ):
        try:
            src = rasterio.open(source, driver="GTiff")
        except rasterio.errors.RasterioIOError as exc:
            msg = f"{shown} could not be read as a GeoTIFF file"
            raise UnprocessableError(msg) from exc
        with src:
            _refuse_raster_references(src, shown)
            yield src


def _refuse_raster_references(src: rasterio.DatasetReader, shown: str) -> None:
    for domain, keys, what in _RASTER_REFERENCES:
        try:
            named = any(src.get_tag_item(key, dm=domain) is not None for key in keys)
        except UnicodeDecodeError:
            # GDAL opens the raw bytes, and `tags()` would drop the item.
            named = True
        if named:
            msg = f"{shown} names {what} outside itself, which is not allowed"
            raise UnprocessableError(msg)


# ETRS89-LAEA's origin, which a code-less copy of it still carries.
_LAEA_EUROPE = {"lat_0": 52.0, "lon_0": 10.0, "x_0": 4321000.0, "y_0": 3210000.0}
_LAEA_TOLERANCE = 1e-6


def _is_laea_europe(crs: rasterio.crs.CRS) -> bool:
    params = crs.to_dict()
    return params.get("proj") == "laea" and all(
        abs(float(params.get(key, 0.0)) - value) <= _LAEA_TOLERANCE
        for key, value in _LAEA_EUROPE.items()
    )


def raster_crs(
    src: rasterio.DatasetReader, name: str | None = None
) -> rasterio.crs.CRS:
    """Return the CRS of the open GeoTIFF `src`.

    A code-less Lambert azimuthal equal area CRS with the parameters of EPSG:3035
    is returned as EPSG:3035, which pyproj can read where it cannot read the
    file's own. Any other CRS is returned as it is. A file without a CRS is
    refused, as guessing one would misplace it silently.
    """
    crs = src.crs
    if crs is None:
        shown = name or Path(src.name).name
        msg = f"{shown} has no CRS, so it cannot be placed on the map"
        raise UnprocessableError(msg)
    if crs.to_epsg() is None and _is_laea_europe(crs):
        return rasterio.crs.CRS.from_epsg(3035)
    return crs


def read_frame(path: Path, name: str | None = None) -> pd.DataFrame:
    """Return the CSV at `path` as a frame; `name` as for `open_dataset`."""
    lowered = path.name.lower()
    compression = next(
        (kind for end, kind in _CSV_COMPRESSION if lowered.endswith(end)), None
    )
    try:
        with open_verified(path) as handle:
            return pd.read_csv(handle, compression=compression)
    except Exception as exc:
        msg = f"{name or path.name} could not be read as a CSV file"
        raise UnprocessableError(msg) from exc


def shown_names(names: Iterable[object]) -> str:
    """Return the names of a file as a refusal lists them."""
    return cut_list(list(names), _NAMES_SHOWN, NAME_CHARS)


def _columns_error(shown: str, frame: pd.DataFrame) -> UnprocessableError:
    msg = (
        f"{shown} has no geometry columns; name lon and lat or wkt. "
        f"Columns: {shown_names(frame.columns)}"
    )
    return UnprocessableError(msg)


def need(frame: pd.DataFrame, *names: str | None) -> None:
    missing = [n for n in names if n is not None and n not in frame.columns]
    if missing:
        msg = f"unknown column {missing[0]!r}. Columns: {shown_names(frame.columns)}"
        raise UnprocessableError(msg)


def _csv_geometry(
    shown: str,
    frame: pd.DataFrame,
    lon: str | None,
    lat: str | None,
    wkt: str | None,
) -> gpd.GeoSeries:
    if wkt is not None:
        need(frame, wkt)
        return gpd.GeoSeries(
            shapely.from_wkt(frame[wkt].astype(str)), index=frame.index
        )
    if lon is not None or lat is not None:
        if lon is None or lat is None:
            msg = "name both lon and lat, or neither"
            raise UnprocessableError(msg)
        need(frame, lon, lat)
        return _points(frame, lon, lat)
    lowered = {str(c).lower(): c for c in frame.columns}
    for x, y in COORDINATE_PAIRS:
        if x in lowered and y in lowered:
            return _points(frame, lowered[x], lowered[y])
    for name in _WKT_COLUMNS:
        if name in lowered:
            return _csv_geometry(shown, frame, None, None, lowered[name])
    raise _columns_error(shown, frame)


def _points(frame: pd.DataFrame, lon: str, lat: str) -> gpd.GeoSeries:
    try:
        x = pd.to_numeric(frame[lon])
        y = pd.to_numeric(frame[lat])
    except (ValueError, TypeError) as exc:
        msg = f"columns {lon!r} and {lat!r} must be numeric"
        raise UnprocessableError(msg) from exc
    return gpd.GeoSeries(gpd.points_from_xy(x, y), index=frame.index)


def numeric_columns(features: gpd.GeoDataFrame) -> list[str]:
    """Return the property columns holding numbers, booleans left out."""
    return [
        str(name)
        for name, dtype in features.dtypes.items()
        if name != features.geometry.name
        and pd.api.types.is_numeric_dtype(dtype)
        and not pd.api.types.is_bool_dtype(dtype)
    ]


def _refuse_linked_crs(path: Path, shown: str) -> None:
    """Refuse the GeoJSON at `path` if a `crs` member links to its definition.

    GDAL also reads text that is not JSON, such as a JSONP call, so text this
    cannot parse is an error and never left to GDAL.
    """

    def crs_types(pairs: list[tuple[str, object]]) -> tuple[str, ...]:
        """Return the object's `type` strings, all that a parent's `crs` needs."""
        # GDAL ends a key at the first NUL.
        members = [(key.partition("\0")[0].lower(), value) for key, value in pairs]
        for key, value in members:
            if key == "crs" and isinstance(value, tuple):
                if set(value) <= _INLINE_CRS_TYPES:
                    continue
                msg = f"{shown} links its coordinate system, which is not allowed"
                raise UnprocessableError(msg)
        return tuple(
            value.lower()
            for key, value in members
            if key == "type" and isinstance(value, str)
        )

    text = path.read_text(encoding="utf-8-sig", errors="replace")
    json.loads(text, strict=False, object_pairs_hook=crs_types)


def read_vector(
    path: Path,
    *,
    lon: str | None = None,
    lat: str | None = None,
    wkt: str | None = None,
    name: str | None = None,
) -> gpd.GeoDataFrame:
    """Features of a GeoJSON or CSV file in EPSG:4326; `name` as for `open_dataset`.

    The GeoJSON driver is pinned so a file cannot pull in other files, as an OGR
    VRT saved under a .geojson name would. A linked CRS is refused, as GDAL would
    fetch it.
    """
    shown = name or path.name
    if Path(shown).suffix.lower() == ".csv":
        frame = read_frame(path, shown)
        try:
            geometry = _csv_geometry(shown, frame, lon, lat, wkt)
        except UnprocessableError:
            raise
        except Exception as exc:
            msg = f"{shown} has unreadable geometry"
            raise UnprocessableError(msg) from exc
        return gpd.GeoDataFrame(frame, geometry=geometry, crs="EPSG:4326")
    try:
        with private_copy(path, shown) as source:
            _refuse_linked_crs(source, shown)
            features = gpd.read_file(f"GeoJSON:{source}")
    except (UnavailableError, UnprocessableError):
        raise
    except Exception as exc:
        msg = f"{shown} could not be read as a vector file"
        raise UnprocessableError(msg) from exc
    if features.crs is None:
        return features.set_crs("EPSG:4326")
    return features.to_crs("EPSG:4326")


def apply_filters(frame: pd.DataFrame, filters: Filters) -> pd.DataFrame:
    """Return the rows whose column equals a filter value, or is one of a list."""
    for column, wanted in filters.items():
        need(frame, column)
        values = wanted if isinstance(wanted, list) else [wanted]
        col = frame[column]
        keep = col.isin(values) | col.astype(str).isin([str(v) for v in values])
        frame = frame[keep]
    return frame


def reduce_dim(da: xr.DataArray, dim: str, how: Reduction) -> xr.DataArray:
    size = da.sizes[dim]
    if how == "mean":
        return da.mean(dim, skipna=True)
    if how == "sum":
        return da.sum(dim, skipna=True, min_count=1)
    if how == "first":
        return da.isel({dim: 0})
    if isinstance(how, int):
        if not -size <= how < size:
            msg = f"index {how} is outside {dim} (size {size})"
            raise UnprocessableError(msg)
        return da.isel({dim: how})
    labels = [str(v) for v in da[dim].to_numpy()] if dim in da.coords else []
    if how not in labels:
        shown = ", ".join(cut(v, NAME_CHARS) for v in labels[:10]) or "no labels"
        msg = f"unknown label {how!r} on {dim}. Labels: {shown}"
        raise UnprocessableError(msg)
    return da.isel({dim: labels.index(how)})
