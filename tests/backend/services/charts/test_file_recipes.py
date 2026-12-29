"""file_outcomes draws the one default figure of a project file."""

from __future__ import annotations

import json
import shutil
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

import numpy as np
import pytest
import rasterio
import xarray as xr
from rasterio.transform import from_origin

from knowledge import Registry
from pypsa_app.backend.schemas.chart_inputs import (
    CoordRange,
    NetcdfDescription,
    NetcdfVariable,
)
from pypsa_app.backend.services.charts.inputs.describe import describe_path
from pypsa_app.backend.services.charts.recipes import FileSubject, file_outcomes
from pypsa_app.backend.services.charts.recipes.paths import path_values
from pypsa_app.backend.services.charts.registry import render_definition
from tests.backend.services.charts.helpers import bound_over
from tests.backend.services.charts.inputs import square, write_grid
from tests.support.knowledge import FIXTURE_TREE, fixture_knowledge

if TYPE_CHECKING:
    from collections.abc import Callable

    from knowledge import Knowledge
    from pypsa_app.backend.schemas.catalogue import CatalogueEntry

MB = 1024 * 1024


def _subject(
    root: Path,
    path: str,
    knowledge: Knowledge | None = None,
    size: int | None = None,
    describe: Callable[[], Any] | None = None,
) -> FileSubject:
    def list_files(folder: str) -> list[str]:
        base = root / folder
        return [p.name for p in base.iterdir() if p.is_file()] if base.is_dir() else []

    return FileSubject(
        path=path,
        size=size,
        knowledge=knowledge or fixture_knowledge(None),
        list_files=list_files,
        describe=describe or (lambda: describe_path(root / path, name=path)),
    )


def _only(subject: FileSubject) -> CatalogueEntry:
    (entry,) = file_outcomes(subject)
    return entry


def _query(entry: CatalogueEntry) -> dict[str, Any]:
    assert entry.definition is not None, entry.skipped
    return entry.definition.query.model_dump(mode="json", exclude_unset=True)


def _renders(root: Path, entry: CatalogueEntry) -> None:
    assert entry.definition is not None, entry.skipped
    window = getattr(entry.definition.query, "window", None)
    files = [*entry.definition.files, *([window.file] if window else [])]
    bound = bound_over("files", {f: root / f for f in files})
    assert render_definition(entry.definition, bound).data


def _geojson(path: Path, *geometries: tuple[dict[str, Any], dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    features = [
        {"type": "Feature", "geometry": geometry, "properties": properties}
        for geometry, properties in geometries
    ]
    path.write_text(json.dumps({"type": "FeatureCollection", "features": features}))


def _polygon(**properties: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    return {"type": "Polygon", "coordinates": [square(0, 0, 1, 1)]}, properties


def _point(**properties: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    return {"type": "Point", "coordinates": [1.0, 2.0]}, properties


def _line(**properties: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    return {"type": "LineString", "coordinates": [[0, 0], [1, 1]]}, properties


# The kind defaults.


def test_a_netcdf_draws_its_first_grid_averaged_over_time(tmp_path: Path) -> None:
    write_grid(tmp_path / "wind.nc")

    entry = _only(_subject(tmp_path, "wind.nc"))

    assert entry.slug == "file-grid"
    assert entry.definition.source == "grid"
    assert _query(entry) == {"variable": "wind", "reduce": {"time": "mean"}}
    _renders(tmp_path, entry)


def test_a_text_variable_is_no_grid(tmp_path: Path) -> None:
    coords = {"lat": [0.0, 1.0], "lon": [0.0, 1.0]}
    country = (("lat", "lon"), np.array([["DE", "FR"], ["DE", "FR"]]))
    wind = (("lat", "lon"), np.ones((2, 2)))
    xr.Dataset({"country": country}, coords).to_netcdf(tmp_path / "text.nc")
    xr.Dataset({"country": country, "wind": wind}, coords).to_netcdf(
        tmp_path / "both.nc"
    )

    assert _only(_subject(tmp_path, "text.nc")).skipped == "NOTHING_TO_DRAW"
    entry = _only(_subject(tmp_path, "both.nc"))
    assert _query(entry) == {"variable": "wind"}
    _renders(tmp_path, entry)


def test_a_projected_netcdf_draws_nothing(tmp_path: Path) -> None:
    write_grid(tmp_path / "laea.nc", lon=(4e6, 5e6), lat=(3e6, 4e6))

    entry = _only(_subject(tmp_path, "laea.nc"))

    assert (entry.slug, entry.skipped) == ("file-grid", "NOTHING_TO_DRAW")


@pytest.mark.parametrize(
    ("kind", "coordinates"),
    [
        ("Polygon", [square(4e6, 3e6, 5e6, 4e6)]),
        ("Point", [4e6, 3e6]),
        ("LineString", [[4e6, 3e6], [5e6, 4e6]]),
    ],
)
def test_a_projected_geojson_draws_nothing(
    tmp_path: Path, kind: str, coordinates: list[Any]
) -> None:
    _geojson(
        tmp_path / "laea.geojson", ({"type": kind, "coordinates": coordinates}, {})
    )

    entry = _only(_subject(tmp_path, "laea.geojson"))

    assert entry.skipped == "NOTHING_TO_DRAW"


def test_a_geotiff_draws_band_one(tmp_path: Path) -> None:
    with rasterio.open(
        tmp_path / "a.tif",
        "w",
        driver="GTiff",
        width=4,
        height=3,
        count=2,
        dtype="float32",
        crs="EPSG:4326",
        transform=from_origin(0, 3, 1, 1),
    ) as dst:
        dst.write(np.ones((2, 3, 4), dtype="float32"))

    entry = _only(_subject(tmp_path, "a.tif"))

    assert entry.slug == "file-raster"
    assert _query(entry) == {"band": 1}
    _renders(tmp_path, entry)


@pytest.mark.parametrize(
    ("side", "bands", "layout", "skipped"),
    [
        (20_000, 1, {"tiled": True}, None),
        (30_000, 1, {"tiled": True}, "TOO_LARGE"),
        (20_000, 2, {"blockysize": 10_000, "interleave": "pixel"}, "TOO_LARGE"),
    ],
    ids=["large", "large-band", "large-block"],
)
def test_a_geotiff_is_limited_by_its_decoded_band_and_block(
    tmp_path: Path, side: int, bands: int, layout: dict[str, Any], skipped: str | None
) -> None:
    # Sparse, so neither writing nor describing it holds the pixels.
    with rasterio.open(
        tmp_path / "a.tif",
        "w",
        driver="GTiff",
        width=side,
        height=side,
        count=bands,
        dtype="uint8",
        crs="EPSG:4326",
        transform=from_origin(0, 30, 0.001, 0.001),
        sparse_ok=True,
        **layout,
    ):
        pass

    entry = _only(_subject(tmp_path, "a.tif"))

    assert (entry.slug, entry.skipped) == ("file-raster", skipped)


def test_polygons_are_coloured_by_area(tmp_path: Path) -> None:
    _geojson(tmp_path / "r.geojson", _polygon(pop=3))

    entry = _only(_subject(tmp_path, "r.geojson"))

    assert (entry.slug, entry.definition.form) == ("file-polygons", "choropleth")
    assert _query(entry) == {"measure": "area"}
    _renders(tmp_path, entry)


@pytest.mark.parametrize(
    ("properties", "query"),
    [
        ({"name": "a", "lon": 1.0, "p_nom": 5}, {"value": "p_nom"}),
        ({"name": "a", "lat": 2.0}, {}),
    ],
    ids=["coloured", "uncoloured"],
)
def test_geojson_points_take_the_first_number_that_is_no_coordinate(
    tmp_path: Path, properties: dict[str, Any], query: dict[str, Any]
) -> None:
    _geojson(tmp_path / "p.geojson", _point(**properties))

    entry = _only(_subject(tmp_path, "p.geojson"))

    assert (entry.slug, entry.definition.form) == ("file-points", "points")
    assert _query(entry) == query
    _renders(tmp_path, entry)


def test_csv_points_win_over_bars(tmp_path: Path) -> None:
    (tmp_path / "p.csv").write_text("name,Latitude,Longitude,p_nom\na,1,2,3\n")

    entry = _only(_subject(tmp_path, "p.csv"))

    assert (entry.slug, entry.definition.form) == ("file-points", "points")
    assert _query(entry) == {"value": "p_nom"}
    _renders(tmp_path, entry)


def test_projected_csv_coordinates_draw_bars(tmp_path: Path) -> None:
    (tmp_path / "p.csv").write_text("name,x,y,p\na,4321000,3210000,3\n")

    entry = _only(_subject(tmp_path, "p.csv"))

    assert entry.slug == "file-bars"
    _renders(tmp_path, entry)


def test_csv_points_skip_the_pandas_index(tmp_path: Path) -> None:
    (tmp_path / "p.csv").write_text("Unnamed: 0,lat,lon,p_nom\n0,1,2,3\n")

    entry = _only(_subject(tmp_path, "p.csv"))

    assert _query(entry) == {"value": "p_nom"}


@pytest.mark.parametrize(
    ("properties", "query"),
    [({"name": "a", "km": 5}, {"value": "km"}), ({"name": "a"}, {})],
    ids=["coloured", "uncoloured"],
)
def test_lines_take_the_first_number(
    tmp_path: Path, properties: dict[str, Any], query: dict[str, Any]
) -> None:
    _geojson(tmp_path / "l.geojson", _line(**properties))

    entry = _only(_subject(tmp_path, "l.geojson"))

    assert (entry.slug, entry.definition.form) == ("file-lines", "lines")
    assert _query(entry) == query
    _renders(tmp_path, entry)


@pytest.mark.parametrize(
    ("text", "query"),
    [
        ("Unnamed: 0,year,tech,capex\n0,2030,wind,5\n", {"x": "tech", "value": "year"}),
        ("Unnamed: 0,capex,opex\n0,5,1\n", {"x": "Unnamed: 0", "value": "capex"}),
        ("capex,opex\n5,1\n", {"x": "opex", "value": "capex"}),
        ("tech,note,capex\nwind,,5\n", {"x": "tech", "value": "capex"}),
        ("year,value,opex\n2030,low,5\n", {"x": "opex", "value": "year"}),
    ],
    ids=[
        "text-x",
        "index-is-no-value",
        "no-text",
        "empty-is-no-value",
        "value-is-no-x",
    ],
)
def test_bars_pick_their_columns(
    tmp_path: Path, text: str, query: dict[str, str]
) -> None:
    (tmp_path / "c.csv").write_text(text)

    entry = _only(_subject(tmp_path, "c.csv"))

    assert (entry.slug, entry.definition.source) == ("file-bars", "table")
    assert _query(entry) == query
    assert entry.title == query["value"]
    _renders(tmp_path, entry)


def test_bars_pass_over_a_column_name_a_query_cannot_hold(tmp_path: Path) -> None:
    long = "n" * 256
    (tmp_path / "t.csv").write_text(f"{long},{long}2,tech,cost\na,1,wind,2\n")

    entry = _only(_subject(tmp_path, "t.csv"))

    assert _query(entry) == {"x": "tech", "value": "cost"}


@pytest.mark.parametrize(("rows", "head"), [(50, None), (51, 50)])
def test_bars_over_a_long_csv_keep_the_first_rows(
    tmp_path: Path, rows: int, head: int | None
) -> None:
    body = "".join(f"t{i},{i}\n" for i in range(rows))
    (tmp_path / "c.csv").write_text("tech,capex\n" + body)

    entry = _only(_subject(tmp_path, "c.csv"))

    assert _query(entry).get("head") == head


# The skips.


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("text.csv", "a,b\nx,y\n"),
        ("one.csv", "capex\n1\n"),
        ("empty.csv", "a,capex\n"),
        (
            "mixed.geojson",
            json.dumps(
                {
                    "type": "FeatureCollection",
                    "features": [
                        {"type": "Feature", "properties": {}, "geometry": g}
                        for g, _ in (_point(), _line())
                    ],
                }
            ),
        ),
    ],
    ids=["no-number", "one-column", "no-rows", "mixed-geometries"],
)
def test_nothing_to_draw(tmp_path: Path, name: str, content: str) -> None:
    (tmp_path / name).write_text(content)

    entry = _only(_subject(tmp_path, name))

    assert (entry.slug, entry.skipped) == ("file-grid", "NOTHING_TO_DRAW")


def _uncalled() -> Any:
    pytest.fail("describe was called")


def test_a_suffix_without_a_reader(tmp_path: Path) -> None:
    entry = _only(_subject(tmp_path, "run.log", describe=_uncalled))

    assert (entry.slug, entry.skipped) == ("file-grid", "NO_READER")


@pytest.mark.parametrize(
    ("name", "slug"),
    [
        ("broken.nc", "file-grid"),
        ("broken.tif", "file-raster"),
        ("broken.json", "file-polygons"),
        ("broken.csv", "file-points"),
    ],
)
def test_an_unreadable_file(tmp_path: Path, name: str, slug: str) -> None:
    (tmp_path / name).write_bytes(b"")

    entry = _only(_subject(tmp_path, name))

    assert (entry.slug, entry.skipped) == (slug, "UNREADABLE")


@pytest.mark.parametrize("name", ["big.csv", "big.geojson"])
def test_a_large_table_or_geojson_is_not_read(tmp_path: Path, name: str) -> None:
    subject = _subject(tmp_path, name, size=256 * MB + 1, describe=_uncalled)

    assert _only(subject).skipped == "TOO_LARGE"


@pytest.mark.parametrize("large", ["variable", "coordinate"])
def test_a_large_grid(tmp_path: Path, large: str) -> None:
    write_grid(tmp_path / "w.nc")
    found = describe_path(tmp_path / "w.nc")
    assert isinstance(found, NetcdfDescription)
    if large == "variable":
        big = NetcdfVariable(
            name="wind", dims=["lat", "lon"], shape=[10_001, 10_000], dtype="float"
        )
        update: dict[str, Any] = {"variables": [big]}
    else:
        update = {"coords": {**found.coords, "step": CoordRange(size=100_000_001)}}
    described = found.model_copy(update=update)

    entry = _only(_subject(tmp_path, "w.nc", describe=lambda: described))

    assert (entry.slug, entry.skipped) == ("file-grid", "TOO_LARGE")


# Knowledge first.

CARD = """\
id: factors
title: Factors
files:
- path: resources/{run}/factor_{technology}.nc
  source: grid
  shows: Onshore factor of {technology}.
  question: Onshore?
  query:
    window:
      file: resources/{run}/onshore.geojson
  board:
  - slug: factor-onwind
    title: Onshore {technology}
    values:
      technology: onwind
- path: resources/{run}/factor_{technology}.nc
  source: grid
  shows: Offshore factor of {technology}.
  question: Offshore?
  query:
    window:
      file: resources/{run}/offshore.geojson
  board:
  - slug: factor-offwind
    title: Offshore wind
    shows: Offshore wind of {run}.
    values:
      technology: offwind-ac
- path: resources/{run}/share_{technology}.nc
  source: grid
  shows: Share of {technology}.
  question: Share?
  query:
    window:
      file: resources/{run}/onshore.geojson
"""


@pytest.fixture
def carded(tmp_path: Path) -> tuple[Path, Knowledge]:
    tree = tmp_path / "knowledge"
    shutil.copytree(FIXTURE_TREE, tree)
    (tree / "models" / "alpha" / "inputs" / "factors.yaml").write_text(CARD)
    project = tmp_path / "project"
    run = project / "resources" / "a" / "b"
    run.mkdir(parents=True)
    for name in ("factor_onwind", "factor_offwind-ac", "factor_solar", "share_solar"):
        write_grid(run / f"{name}.nc")
    for name in ("onshore", "offshore"):
        cover = {"type": "Polygon", "coordinates": [square(0, 10, 4, 13)]}
        _geojson(run / f"{name}.geojson", (cover, {}))
    return project, Registry.open(tree).knowledge("alpha")


@pytest.mark.parametrize(
    ("name", "slug", "title", "role", "window"),
    [
        (
            "factor_onwind",
            "factor-onwind",
            "Onshore onwind",
            "Onshore factor of onwind.",
            "onshore",
        ),
        (
            "factor_offwind-ac",
            "factor-offwind",
            "Offshore wind",
            "Offshore wind of a/b.",
            "offshore",
        ),
        (
            "share_solar",
            "card-figure",
            "share_solar",
            "Share of solar.",
            "onshore",
        ),
    ],
)
def test_a_matching_card_row_gives_the_entry(
    carded: tuple[Path, Knowledge],
    name: str,
    slug: str,
    title: str,
    role: str,
    window: str,
) -> None:
    project, knowledge = carded
    path = f"resources/a/b/{name}.nc"

    entry = _only(_subject(project, path, knowledge, describe=_uncalled))

    assert (entry.slug, entry.title, entry.role) == (slug, title, role)
    assert entry.definition.files == [path]
    assert entry.definition.query.window.file == f"resources/a/b/{window}.geojson"
    _renders(project, entry)


def test_a_file_no_slot_claims_among_several_rows_falls_back_to_the_kind_default(
    carded: tuple[Path, Knowledge],
) -> None:
    project, knowledge = carded

    entry = _only(_subject(project, "resources/a/b/factor_solar.nc", knowledge))

    assert entry.slug == "file-grid"


def test_a_missing_window_file_falls_back_to_the_kind_default(
    carded: tuple[Path, Knowledge],
) -> None:
    project, knowledge = carded
    (project / "resources" / "a" / "b" / "onshore.geojson").unlink()
    path = "resources/a/b/factor_onwind.nc"

    entry = _only(_subject(project, path, knowledge))

    assert entry.slug == "file-grid"
    assert PurePosixPath(entry.definition.files[0]).name == "factor_onwind.nc"


@pytest.mark.parametrize(
    ("template", "path", "values"),
    [
        ("r/{run}/a.csv", "r/x/y/a.csv", {"run": "x/y"}),
        ("r/a_{t}.csv", "r/a_x/y.csv", None),
        ("r/{t}/a_{t}.csv", "r/x/a_x.csv", {"t": "x"}),
        ("r/{t}/a_{t}.csv", "r/x/a_y.csv", None),
        ("r/a.csv", "r/a.csv", {}),
        ("r/a.csv", "r/aXcsv", None),
    ],
)
def test_path_values(template: str, path: str, values: dict[str, str] | None) -> None:
    assert path_values(template, path) == values
