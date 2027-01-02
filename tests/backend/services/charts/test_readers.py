"""The chart readers refuse files that pull in other files."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest
import rasterio
import xarray as xr
from rasterio.enums import Resampling
from rasterio.transform import from_origin

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.services.charts.inputs.readers import (
    need,
    open_dataset,
    open_raster,
    read_frame,
    read_vector,
)
from tests.support.linked_files import (
    MARKER,
    REFERENCES,
    write_linked_file,
    write_marker,
)

GALLERY_INPUTS = Path(__file__).parent / "gallery_inputs"


def _write_tif(path: Path, size: int = 4, fill: int = 0) -> Path:
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=size,
        height=size,
        count=1,
        dtype="int16",
        crs="EPSG:4326",
        transform=from_origin(0, 2, 0.5, 0.5),
    ) as dst:
        dst.write(np.full((size, size), fill, dtype="int16"), 1)
    return path


@pytest.fixture
def outside(tmp_path: Path) -> dict[str, Path]:
    root = tmp_path / "outside"
    root.mkdir()
    tif = _write_tif(root / "secret.tif", size=2, fill=7)
    geojson = root / "secret.geojson"
    geojson.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"name": "secret"},
                        "geometry": {"type": "Point", "coordinates": [1.0, 1.0]},
                    }
                ],
            }
        )
    )
    return {"tif": tif, "geojson": geojson}


@pytest.fixture
def project(tmp_path: Path, outside: dict[str, Path]) -> dict[str, Path]:
    root = tmp_path / "project"
    root.mkdir()
    vrt = root / "map.tif"
    vrt.write_text(
        f"""<VRTDataset rasterXSize="2" rasterYSize="2">
  <SRS>EPSG:4326</SRS>
  <GeoTransform>0, 1, 0, 2, 0, -1</GeoTransform>
  <VRTRasterBand dataType="Int16" band="1">
    <SimpleSource>
      <SourceFilename relativeToVRT="0">{outside["tif"]}</SourceFilename>
      <SourceBand>1</SourceBand>
    </SimpleSource>
  </VRTRasterBand>
</VRTDataset>
"""
    )
    ogr_vrt = root / "shapes.geojson"
    ogr_vrt.write_text(
        f"""<OGRVRTDataSource>
  <OGRVRTLayer name="shapes">
    <SrcDataSource>{outside["geojson"]}</SrcDataSource>
    <SrcLayer>secret</SrcLayer>
  </OGRVRTLayer>
</OGRVRTDataSource>
"""
    )
    return {"tif": vrt, "geojson": ogr_vrt}


def test_virtual_raster_is_refused(project: dict[str, Path]) -> None:
    with (
        pytest.raises(UnprocessableError, match="GeoTIFF"),
        open_raster(project["tif"]) as src,
    ):
        src.read(1)


def test_virtual_vector_is_refused(project: dict[str, Path]) -> None:
    with pytest.raises(UnprocessableError, match="vector file"):
        read_vector(project["geojson"])


def test_plain_geotiff_still_reads(outside: dict[str, Path]) -> None:
    with open_raster(outside["tif"]) as src:
        assert src.read(1).tolist() == [[7, 7], [7, 7]]


def test_plain_geojson_still_reads(outside: dict[str, Path]) -> None:
    features = read_vector(outside["geojson"])
    assert features["name"].tolist() == ["secret"]


def test_sidecar_overview_is_ignored(tmp_path: Path, outside: dict[str, Path]) -> None:
    root = tmp_path / "project"
    root.mkdir()
    tif = _write_tif(root / "map.tif")
    (root / "map.tif.ovr").write_text(
        f"""<VRTDataset rasterXSize="2" rasterYSize="2">
  <VRTRasterBand dataType="Int16" band="1">
    <SimpleSource>
      <SourceFilename relativeToVRT="0">{outside["tif"]}</SourceFilename>
      <SourceBand>1</SourceBand>
    </SimpleSource>
  </VRTRasterBand>
</VRTDataset>
"""
    )
    with open_raster(tif) as src:
        assert src.overviews(1) == []
        assert src.read(1, out_shape=(2, 2)).tolist() == [[0, 0], [0, 0]]


@pytest.mark.parametrize("kind", REFERENCES)
def test_netcdf_with_data_in_another_file_is_refused(tmp_path: Path, kind: str) -> None:
    marker = write_marker(tmp_path / "outside")
    path = write_linked_file(tmp_path / "cells.nc", kind, marker)

    # Proves the crafted file would leak, so the refusal is not vacuous.
    with xr.open_dataset(path) as ds:
        assert ds["leak"].to_numpy().astype("i1").tobytes() == MARKER

    with (
        pytest.raises(UnprocessableError, match=REFERENCES[kind]) as refusal,
        open_dataset(path, "maps/cells.nc"),
    ):
        pass
    assert "maps/cells.nc" in str(refusal.value)
    assert str(tmp_path) not in str(refusal.value)


def test_netcdf_swapped_after_the_check_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "cells.nc"
    xr.Dataset({"v": ("x", [1, 2, 3])}).to_netcdf(path)
    marker = write_marker(tmp_path / "outside")
    evil = write_linked_file(tmp_path / "evil.nc", "storage", marker)
    real = xr.open_dataset

    def swap_then_open(*args: Any, **kwargs: Any) -> xr.Dataset:
        evil.replace(path)
        return real(*args, **kwargs)

    monkeypatch.setattr(xr, "open_dataset", swap_then_open)
    with open_dataset(path) as ds:
        assert list(ds) == ["v"]


def test_plain_netcdf4_still_reads() -> None:
    with open_dataset(GALLERY_INPUTS / "cells.nc") as ds:
        assert ds.sizes


def test_classic_netcdf_still_reads(tmp_path: Path) -> None:
    path = tmp_path / "classic.nc"
    xr.Dataset({"v": ("x", [1, 2, 3])}).to_netcdf(path, format="NETCDF3_CLASSIC")
    with open_dataset(path) as ds:
        assert ds["v"].to_numpy().tolist() == [1, 2, 3]


@pytest.mark.parametrize(
    ("domain", "key", "reason"),
    [
        ("OVERVIEWS", "OVERVIEW_FILE", "an overview file"),
        ("OVERVIEWS", "overview_file", "an overview file"),
        ("GEOLOCATION", "X_DATASET", "a geolocation dataset"),
        ("GEOLOCATION", "Y_DATASET", "a geolocation dataset"),
    ],
)
def test_geotiff_naming_another_file_is_refused(
    tmp_path: Path, outside: dict[str, Path], domain: str, key: str, reason: str
) -> None:
    tif = _write_tif(tmp_path / "map.tif")
    with rasterio.open(tif, "r+") as dst:
        dst.update_tags(ns=domain, **{key: str(outside["tif"])})
    with (
        pytest.raises(UnprocessableError, match=reason) as refusal,
        open_raster(tif, "maps/map.tif"),
    ):
        pass
    assert "maps/map.tif" in str(refusal.value)
    assert str(tmp_path) not in str(refusal.value)


def test_geotiff_naming_another_file_in_undecodable_text_is_refused(
    tmp_path: Path,
) -> None:
    tif = _write_tif(tmp_path / "map.tif")
    with rasterio.open(tif, "r+") as dst:
        dst.update_tags(ns="OVERVIEWS", OVERVIEW_FILE="QQQQ.tif")
    tif.write_bytes(tif.read_bytes().replace(b"QQQQ", b"QQ\xffQ"))
    with (
        pytest.raises(UnprocessableError, match="an overview file"),
        open_raster(tif),
    ):
        pass


def test_geotiff_with_internal_overviews_still_reads(tmp_path: Path) -> None:
    tif = _write_tif(tmp_path / "map.tif", size=64)
    with rasterio.open(tif, "r+") as dst:
        dst.build_overviews([2], Resampling.nearest)
    with open_raster(tif) as src:
        assert src.overviews(1) == [2]


_POINT = '{"type": "Point", "coordinates": [1.0, 1.0]}'
_LINK = '{"type": "link", "properties": {"href": "http://127.0.0.1:9/crs"}}'


def _collection(crs: str) -> str:
    feature = f'{{"type": "Feature", "properties": {{"a": 1}}, "geometry": {_POINT}}}'
    return f'{{"type": "FeatureCollection", {crs} "features": [{feature}]}}'


LINKED_CRS = {
    "link": _collection(f'"crs": {_LINK},'),
    "url": _collection(f'"crs": {_LINK.replace("link", "url")},'),
    "upper-key": _collection(f'"CRS": {_LINK},'),
    "upper-type": _collection(f'"crs": {_LINK.replace("link", "LINK")},'),
    "upper-type-key": _collection(f'"crs": {_LINK.replace("type", "TYPE")},'),
    "escaped-key": _collection(f'"\\u0063rs": {_LINK},'),
    # GDAL ends a key at the first NUL.
    "key-with-nul": _collection(f'"crs\\u0000x": {_LINK},'),
    "first-duplicate": _collection(f'"crs": {_LINK}, "crs": null,'),
    "last-duplicate": _collection(f'"crs": null, "crs": {_LINK},'),
    "duplicate-type": _collection(
        f'"crs": {_LINK.replace("{", '{"type": "name", ', 1)},'
    ),
    "bare-geometry": f'{{"crs": {_LINK}, {_POINT[1:]}',
    "nested-geometry": _collection("").replace(
        _POINT, f'{{"crs": {_LINK}, {_POINT[1:]}'
    ),
    "control-character": _collection(f'"note": "a\tb", "crs": {_LINK},'),
}


@pytest.fixture
def no_vector_open(monkeypatch: pytest.MonkeyPatch) -> None:
    def opened(*_: object, **__: object) -> None:
        pytest.fail("GDAL opened a refused file")

    monkeypatch.setattr(gpd, "read_file", opened)


@pytest.mark.usefixtures("no_vector_open")
@pytest.mark.parametrize("text", LINKED_CRS.values(), ids=LINKED_CRS.keys())
def test_geojson_with_a_linked_crs_is_refused(tmp_path: Path, text: str) -> None:
    path = tmp_path / "shapes.geojson"
    path.write_text(text)
    with pytest.raises(UnprocessableError, match="links its coordinate system") as exc:
        read_vector(path, name="maps/shapes.geojson")
    assert "maps/shapes.geojson" in str(exc.value)
    assert "127.0.0.1" not in str(exc.value)


def _read_csv(path: Path) -> object:
    return list(read_frame(path).columns)


def _read_tif(path: Path) -> object:
    with open_raster(path) as src:
        return src.read(1).tolist()


def _read_netcdf(path: Path) -> object:
    with open_dataset(path) as ds:
        return list(ds)


_SWAPPABLE = {
    "csv": (lambda path: path.write_text("marker\n1\n"), _read_csv),
    "tif": (_write_tif, _read_tif),
    "nc": (lambda path: xr.Dataset({"v": ("x", [1])}).to_netcdf(path), _read_netcdf),
}


@pytest.mark.parametrize("swapped", ["file", "folder"])
@pytest.mark.parametrize("suffix", _SWAPPABLE)
def test_an_input_swapped_for_a_link_after_the_check_is_refused(
    tmp_path: Path, suffix: str, swapped: str
) -> None:
    write, read = _SWAPPABLE[suffix]
    folder, outside = tmp_path / "inputs", tmp_path / "outside"
    folder.mkdir()
    outside.mkdir()
    path = folder / f"data.{suffix}"
    write(path)
    write(outside / path.name)
    if swapped == "file":
        path.unlink()
        path.symlink_to(outside / path.name)
    else:
        folder.rename(tmp_path / "aside")
        folder.symlink_to(outside)

    with pytest.raises(UnprocessableError) as refusal:
        read(path)
    assert str(tmp_path) not in str(refusal.value)


def test_geojson_swapped_after_the_check_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "shapes.geojson"
    path.write_text(_collection('"name": "checked",'))
    real = gpd.read_file

    def swap_then_open(*args: Any, **kwargs: Any) -> gpd.GeoDataFrame:
        path.write_text("swapped")
        return real(*args, **kwargs)

    monkeypatch.setattr(gpd, "read_file", swap_then_open)
    assert len(read_vector(path)) == 1


@pytest.mark.usefixtures("no_vector_open")
@pytest.mark.parametrize(
    "text",
    [
        f"loadGeoJSON({_collection(f'"crs": {_LINK},')})",
        _collection(f'"crs": {_LINK},')[:-1] + ",}",
        "[" * 200_000,
    ],
    ids=["jsonp", "trailing-comma", "too-deep"],
)
def test_geojson_python_cannot_parse_is_refused(tmp_path: Path, text: str) -> None:
    path = tmp_path / "shapes.geojson"
    path.write_text(text)
    with pytest.raises(UnprocessableError, match="could not be read as a vector file"):
        read_vector(path)


@pytest.mark.parametrize(
    "crs",
    [
        '"crs": {"type": "name", "properties": {"name": "EPSG:4326"}},',
        '"crs": null,',
        "",
    ],
    ids=["named", "null", "absent"],
)
@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
def test_self_contained_geojson_still_reads(
    tmp_path: Path, crs: str, encoding: str
) -> None:
    path = tmp_path / "shapes.geojson"
    path.write_text(_collection(crs), encoding=encoding)
    assert read_vector(path)["a"].tolist() == [1]


@pytest.mark.parametrize("suffix", [".gz", ".BZ2", ".xz", ".zip", ".tar", ".tar.gz"])
def test_a_compressed_csv_reads(tmp_path: Path, suffix: str) -> None:
    path = tmp_path / f"costs.csv{suffix}"
    frame = pd.DataFrame({"a": [1, 2]})
    frame.to_csv(path, index=False)
    pd.testing.assert_frame_equal(read_frame(path), frame)


def test_a_refused_column_lists_the_others_cut_and_capped() -> None:
    frame = pd.DataFrame(columns=[f"{i}" + "c" * 5000 for i in range(500)])
    with pytest.raises(UnprocessableError, match=r"… \+450 more$") as refused:
        need(frame, "missing")
    assert len(str(refused.value)) < 11_000
