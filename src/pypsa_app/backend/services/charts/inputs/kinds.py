"""The file suffixes the chart inputs recognise, shared by describe and the sources."""

from __future__ import annotations

__all__ = [
    "COORDINATE_PAIRS",
    "CSV",
    "MAX_BLOCK_BYTES",
    "MAX_LAT",
    "MAX_LON",
    "NETCDF",
    "RASTER",
    "VECTOR",
    "X_DIMS",
    "Y_DIMS",
]

NETCDF = frozenset({".nc", ".nc4", ".netcdf"})
RASTER = frozenset({".tif", ".tiff"})
VECTOR = frozenset({".geojson", ".json"})
CSV = frozenset({".csv"})

# The column names a CSV's points are read from, x first.
COORDINATE_PAIRS = (
    ("lon", "lat"),
    ("longitude", "latitude"),
    ("x", "y"),
)
# The dimension names a gridded variable's axes default to.
X_DIMS = ("x", "lon", "longitude")
Y_DIMS = ("y", "lat", "latitude")
# Coordinates beyond these are projected, not lon/lat degrees.
MAX_LON = 360.0
MAX_LAT = 90.0
# GDAL decodes a raster block whole, so above this even a small read is too large.
MAX_BLOCK_BYTES = 256 * 1024 * 1024
