"""Readers of a run's input files: NetCDF, vector files and CSV tables."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import geopandas as gpd
import pandas as pd
import rasterio
import rasterio.crs  # ty: ignore[import-not-found]
import rasterio.errors
import shapely
import xarray as xr

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.utils.hdf5 import HDF5_LOCK

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping

    from pypsa_app.backend.schemas.chart_inputs import Filters, Reduction

__all__ = [
    "apply_filters",
    "local_path",
    "need",
    "open_dataset",
    "open_raster",
    "raster_crs",
    "read_frame",
    "read_vector",
    "reduce_dim",
]

_COORDINATE_PAIRS = (
    ("lon", "lat"),
    ("longitude", "latitude"),
    ("x", "y"),
)
_WKT_COLUMNS = ("wkt", "geometry")


def local_path(locals_: Mapping[str, Path], file: str) -> Path:
    """Return the resolved path of the project-relative `file`."""
    key = PurePosixPath(file).as_posix()
    try:
        return locals_[key]
    except KeyError:
        msg = f"file {file!r} was not resolved for this chart"
        raise UnprocessableError(msg) from None


@contextmanager
def open_dataset(path: Path, name: str | None = None) -> Generator[xr.Dataset]:
    """Return the NetCDF file at `path`, opened lazily under the HDF5 lock.

    `name` is the workdir path a failure names, as `path` may be a store copy
    named by its hash. Select and `.load()` what is needed inside the block: the
    lock is held and the file open until it exits.
    """
    with HDF5_LOCK:
        try:
            ds = xr.open_dataset(path)
        except Exception as exc:
            msg = f"{name or path.name} could not be read as a NetCDF file"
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
    driver and is read on every decimated read.
    """
    with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR"):
        try:
            src = rasterio.open(path, driver="GTiff")
        except rasterio.errors.RasterioIOError as exc:
            msg = f"{name or path.name} could not be read as a GeoTIFF file"
            raise UnprocessableError(msg) from exc
        with src:
            yield src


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
    try:
        return pd.read_csv(path)
    except Exception as exc:
        msg = f"{name or path.name} could not be read as a CSV file"
        raise UnprocessableError(msg) from exc


def _columns_error(shown: str, frame: pd.DataFrame) -> UnprocessableError:
    msg = (
        f"{shown} has no geometry columns; name lon and lat or wkt. "
        f"Columns: {', '.join(map(str, frame.columns))}"
    )
    return UnprocessableError(msg)


def need(frame: pd.DataFrame, *names: str | None) -> None:
    missing = [n for n in names if n is not None and n not in frame.columns]
    if missing:
        msg = (
            f"unknown column {missing[0]!r}. "
            f"Columns: {', '.join(map(str, frame.columns))}"
        )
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
    for x, y in _COORDINATE_PAIRS:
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
    VRT saved under a .geojson name would.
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
        features = gpd.read_file(f"GeoJSON:{path}")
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
        shown = ", ".join(labels[:10]) or "no labels"
        msg = f"unknown label {how!r} on {dim}. Labels: {shown}"
        raise UnprocessableError(msg)
    return da.isel({dim: labels.index(how)})
