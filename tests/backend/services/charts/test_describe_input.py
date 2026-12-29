"""describe_input over the committed gallery input files."""

from __future__ import annotations

import asyncio
import errno
import tempfile
from pathlib import Path
from typing import Any, cast

import numpy as np
import pytest
import rasterio
import xarray as xr
from rasterio.transform import from_origin

from pypsa_app.backend.errors import UnavailableError, UnprocessableError
from pypsa_app.backend.schemas.chart_inputs import (
    CsvDescription,
    FileDescription,
    NetcdfDescription,
    RasterDescription,
    VectorDescription,
)
from pypsa_app.backend.services.charts.inputs import describe
from pypsa_app.backend.services.charts.inputs.readers import raster_crs

INPUTS = Path(__file__).parent / "gallery_inputs"


def _describe(path: str) -> FileDescription:
    return describe.describe_path(INPUTS / path)


def test_netcdf() -> None:
    d = _describe("cells.nc")

    assert isinstance(d, NetcdfDescription)
    assert d.kind == "netcdf"
    (var,) = d.variables
    assert var.name == "wind"
    assert var.dims == ["time", "lat", "lon"]
    assert var.shape == [2, 6, 6]
    assert (var.long_name, var.units) == ("Wind capacity factor", "1")
    assert d.coords["lon"].size == 6
    assert (d.coords["lon"].min, d.coords["lon"].max) == (6.5, 11.5)
    assert d.attrs["title"] == "Synthetic wind capacity factors"


def test_nc4_and_netcdf_suffixes_describe_as_netcdf(tmp_path: Path) -> None:
    for suffix in (".nc4", ".netcdf"):
        copy = tmp_path / f"cells{suffix}"
        copy.write_bytes((INPUTS / "cells.nc").read_bytes())

        assert isinstance(describe.describe_path(copy), NetcdfDescription)


@pytest.mark.parametrize(
    ("values", "extent"),
    [
        (np.array(["wind", "gas", "solar"], dtype="<U5"), ("gas", "wind")),
        (np.array(["wind", "gas", "solar"], dtype=object), ("gas", "wind")),
        (np.array(["wind", "gas", "s\u00fcd".encode()], dtype="S5"), ("gas", "wind")),
        (np.array([True, False, True]), ("False", "True")),
        (
            np.array(
                ["2030-01-02", "2030-01-01", "2030-01-03"], dtype="datetime64[ns]"
            ),
            ("2030-01-01T00:00:00.000000000", "2030-01-03T00:00:00.000000000"),
        ),
        (
            np.array([10, 9], dtype="timedelta64[ns]"),
            ("9 nanoseconds", "10 nanoseconds"),
        ),
    ],
    ids=["str", "object", "bytes", "bool", "datetime", "timedelta"],
)
def test_a_non_numeric_coordinate_has_its_first_and_last_text(
    tmp_path: Path, values: np.ndarray, extent: tuple[str, str]
) -> None:
    path = tmp_path / "coords.nc"
    xr.Dataset(coords={"name": values}).to_netcdf(path)

    d = describe.describe_path(path)

    assert isinstance(d, NetcdfDescription)
    assert (d.coords["name"].min, d.coords["name"].max) == extent


def test_a_large_coordinate_is_not_read(tmp_path: Path) -> None:
    path = tmp_path / "coords.nc"
    big = np.zeros((2, describe.MAX_COORD_BYTES // 2 + 1), "i1")
    coords = {"x": np.arange(3.0), "big": (("a", "b"), big)}
    xr.Dataset(coords=coords).to_netcdf(path, encoding={"big": {"zlib": True}})

    d = describe.describe_path(path)

    assert isinstance(d, NetcdfDescription)
    assert (d.coords["x"].min, d.coords["x"].max) == (0.0, 2.0)
    assert (d.coords["big"].size, d.coords["big"].min) == (big.size, None)


def test_attribute_strings_are_cut(tmp_path: Path) -> None:
    path = tmp_path / "a.nc"
    xr.Dataset(attrs={"note": "x" * 500}).to_netcdf(path)

    d = describe.describe_path(path)

    assert isinstance(d, NetcdfDescription)
    assert d.attrs["note"] == "x" * 199 + "\u2026"


def test_vector() -> None:
    d = _describe("regions.geojson")

    assert isinstance(d, VectorDescription)
    assert d.kind == "geojson"
    assert d.geometry_types == ["Polygon"]
    assert d.features == 3
    assert d.properties == ["region", "name"]
    assert d.bbox == (6.0, 47.0, 12.0, 53.0)
    assert d.crs == "EPSG:4326"


def test_vector_lists_the_numeric_properties_without_booleans(tmp_path: Path) -> None:
    path = tmp_path / "n.geojson"
    path.write_text(
        '{"type":"FeatureCollection","features":['
        '{"type":"Feature","properties":{"name":"A","mw":3.5,"ok":true,"n":2},'
        '"geometry":{"type":"Point","coordinates":[0,0]}}]}'
    )

    d = describe.describe_path(path)

    assert isinstance(d, VectorDescription)
    assert d.numeric == ["mw", "n"]


def test_an_empty_vector_file_has_no_bbox(tmp_path: Path) -> None:
    empty = tmp_path / "empty.geojson"
    empty.write_text('{"type": "FeatureCollection", "features": []}')

    d = describe.describe_path(empty)

    assert isinstance(d, VectorDescription)
    assert (d.features, d.bbox) == (0, None)


def test_csv() -> None:
    d = _describe("plants.csv")

    assert isinstance(d, CsvDescription)
    assert d.kind == "csv"
    assert d.rows == 8
    assert [(c.name, c.dtype) for c in d.columns][:2] == [
        ("name", "str"),
        ("lon", "float"),
    ]
    assert len(d.sample) == 5
    assert d.sample[0]["name"] == "Alder"


def test_raster() -> None:
    d = _describe("cells.tif")

    assert isinstance(d, RasterDescription)
    assert d.kind == "raster"
    assert (d.bands, d.dtype, d.crs) == (1, "uint8", "EPSG:3035")
    assert (d.width, d.height) == (24, 24)
    assert d.bounds == (4016000.0, 2638000.0, 4736000.0, 3358000.0)
    assert d.pixel_size == (30000.0, 30000.0)
    assert d.bbox == pytest.approx((5.4282, 46.7188, 16.2141, 53.3299), abs=1e-3)
    assert d.nodata == 255
    assert d.values is not None
    assert {(v.value, v.count) for v in d.values} == {
        (12, 132),
        (21, 140),
        (31, 144),
        (41, 144),
    }
    assert [v.count for v in d.values] == sorted(
        (v.count for v in d.values), reverse=True
    )
    assert d.values_truncated is False


def _write_tif(path: Path, data: np.ndarray, **kwargs: Any) -> None:
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=data.shape[1],
        height=data.shape[0],
        count=1,
        dtype=data.dtype,
        transform=from_origin(6, 53, 0.1, 0.1),
        **kwargs,
    ) as dst:
        dst.write(data, 1)


def test_a_float_raster_has_no_values(tmp_path: Path) -> None:
    path = tmp_path / "f.tif"
    _write_tif(
        path, np.random.default_rng(0).random((20, 30), "float32"), crs="EPSG:4326"
    )

    d = describe.describe_path(path)

    assert isinstance(d, RasterDescription)
    assert (d.values, d.values_truncated) == (None, False)
    assert d.nodata is None
    assert d.bbox == pytest.approx((6.0, 51.0, 9.0, 53.0))


def test_the_most_frequent_values_are_kept(tmp_path: Path) -> None:
    path = tmp_path / "many.tif"
    data = (np.arange(100 * 100) % 70).astype("uint8").reshape(100, 100)
    data[:, :10] = 5
    _write_tif(path, data, crs="EPSG:4326")

    d = describe.describe_path(path)

    assert isinstance(d, RasterDescription)
    assert d.values is not None
    assert len(d.values) == 64
    assert d.values[0].value == 5
    assert d.values_truncated is True


def test_a_raster_without_a_crs_is_a_422(tmp_path: Path) -> None:
    path = tmp_path / "nocrs.tif"
    _write_tif(path, np.ones((4, 4), "uint8"))

    with pytest.raises(UnprocessableError, match="no CRS"):
        describe.describe_path(path)


def _laea_wkt(lat: float, lon: float, east: float, north: float) -> str:
    """A LAEA CRS whose datum carries no code, so it has no EPSG code."""
    return (
        'PROJCS["Custom LAEA",GEOGCS["GCS_Custom",DATUM["D_Custom",'
        'SPHEROID["GRS 1980",6378137,298.257222101]],PRIMEM["Greenwich",0],'
        'UNIT["degree",0.0174532925199433]],'
        'PROJECTION["Lambert_Azimuthal_Equal_Area"],'
        f'PARAMETER["latitude_of_center",{lat}],'
        f'PARAMETER["longitude_of_center",{lon}],'
        f'PARAMETER["false_easting",{east}],PARAMETER["false_northing",{north}],'
        'UNIT["metre",1]]'
    )


_LAEA_WKT = _laea_wkt(52, 10, 4321000, 3210000)


def test_a_laea_crs_with_the_epsg_3035_parameters_is_epsg_3035(tmp_path: Path) -> None:
    path = tmp_path / "laea.tif"
    _write_tif(path, np.ones((4, 4), "uint8"), crs=_LAEA_WKT)
    with rasterio.open(path) as src:
        assert src.crs.to_epsg() is None

        assert raster_crs(src).to_epsg() == 3035


def test_a_laea_crs_with_other_parameters_is_kept(tmp_path: Path) -> None:
    path = tmp_path / "africa.tif"
    _write_tif(path, np.ones((4, 4), "uint8"), crs=_laea_wkt(0, 20, 0, 0))
    with rasterio.open(path) as src:
        assert raster_crs(src) == src.crs


def test_a_corrupt_tif_is_a_422(tmp_path: Path) -> None:
    path = tmp_path / "bad.tif"
    path.write_bytes(b"not a tiff")

    with pytest.raises(UnprocessableError, match="could not be read as a GeoTIFF"):
        describe.describe_path(path)


def test_a_raster_that_opens_but_cannot_be_described_is_a_logged_422(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "site.tif"
    _write_tif(path, np.ones((4, 4), "uint8"), crs='LOCAL_CS["site",UNIT["metre",1]]')

    with pytest.raises(UnprocessableError, match=r"data/site\.tif could not be read"):
        describe.describe_path(path, name="data/site.tif")
    [record] = [r for r in caplog.records if r.name == describe.__name__]
    assert (record.levelname, record.path) == ("WARNING", "data/site.tif")
    assert record.exc_info


def test_a_raster_cut_short_is_a_422(tmp_path: Path) -> None:
    path = tmp_path / "cut.tif"
    _write_tif(path, np.ones((500, 500), "uint8"), crs="EPSG:4326")
    path.write_bytes(path.read_bytes()[:100_000])

    with pytest.raises(UnprocessableError, match="could not be read"):
        describe.describe_path(path)


def test_another_crs_without_an_epsg_code_is_kept(tmp_path: Path) -> None:
    path = tmp_path / "other.tif"
    wkt = _LAEA_WKT.replace("Lambert_Azimuthal_Equal_Area", "Albers_Conic_Equal_Area")
    _write_tif(path, np.ones((4, 4), "uint8"), crs=wkt)
    with rasterio.open(path) as src:
        assert raster_crs(src) == src.crs


def test_an_unsupported_suffix_is_a_422() -> None:
    with pytest.raises(UnprocessableError, match="NetCDF, GeoTIFF, GeoJSON or CSV"):
        _describe("notes.txt")
    with pytest.raises(UnprocessableError, match="NetCDF, GeoTIFF, GeoJSON or CSV"):
        asyncio.run(
            describe.describe_input(cast("Any", None), cast("Any", None), "a.txt")
        )


@pytest.mark.parametrize("name", ["cells.nc", "points.geojson"])
def test_a_failed_private_copy_stays_a_503(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    source = tmp_path / name
    source.write_bytes((INPUTS / name).read_bytes())

    def full(*_: object, **__: object) -> str:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(tempfile, "mkdtemp", full)
    with pytest.raises(UnavailableError, match="could not be copied"):
        describe.describe_path(source)


def test_describe_path_keeps_full_names_for_queries(tmp_path: Path) -> None:
    path = tmp_path / "a.csv"
    path.write_text(f"{'n' * 300}\n1\n")

    d = describe.describe_path(path)

    assert isinstance(d, CsvDescription)
    assert d.columns[0].name == "n" * 300
    assert d.sample == [{"n" * 300: 1}]


def test_clashing_long_names_cost_a_bounded_number_of_cuts() -> None:
    cuts: list[str] = []

    class Name(str):
        __slots__ = ()

        def __str__(self) -> str:
            cuts.append(self)
            return self[:]

    short = describe._short_names()

    names = {short(Name("x" * 200 + str(i))) for i in range(100)}

    assert len(names) == 100
    assert 100 <= len(cuts) <= 200
