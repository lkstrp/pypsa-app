"""The map context: tiles to roles at the window's scale, without a server."""

from __future__ import annotations

import json
import os
import threading
import time
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from mapbox_vector_tile.Mapbox import vector_tile_pb2

from pypsa_app.backend.schemas.chart_inputs import GeometryData
from pypsa_app.backend.schemas.charts import (
    ChartPayload,
    GeoData,
    GeoPie,
    PieSlice,
    TableData,
)
from pypsa_app.backend.services.charts import cache
from pypsa_app.backend.services.charts.osm import (
    CREDIT,
    OFFLINE_NOTE,
    DiskTileStore,
    MemoryTileStore,
    Window,
    context_for,
    default_store,
    pie_window,
    tile_cache_dir,
    tiles_for,
    with_ground,
    zoom_for,
)
from tests.backend.services.charts.helpers import file_bound
from tests.support.settings import settings_override
from tests.support.tiles import SyntheticTileStore, synthetic_tile

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from pypsa_app.backend.services.charts.bound import Bound


SH = Window(7.3, 53.1, 11.8, 55.4)
EUROPE = Window(-12.0, 34.0, 32.0, 72.0)


def _points(coordinates: Any) -> Iterator[tuple[float, float]]:
    """Every lon/lat pair of a nested GeoJSON coordinate array."""
    if coordinates and isinstance(coordinates[0], (int, float)):
        yield coordinates[0], coordinates[1]
        return
    for part in coordinates:
        yield from _points(part)


def test_the_zoom_follows_the_window_scale_and_caps_the_tile_count() -> None:
    assert zoom_for(SH) == 9
    assert zoom_for(Window(5.0, 47.0, 15.5, 55.5)) == 7  # a country
    assert zoom_for(EUROPE) == 5
    # a tall region would take hundreds of z9 tiles: it steps out
    assert zoom_for(Window(5.0, 36.0, 10.9, 60.0)) < 9
    assert len(tiles_for(SH, 9)) == 49
    assert tiles_for(Window(0.0, 0.1, 0.1, 0.2), 1) == [(1, 0)]


def test_a_tile_lands_in_lon_lat_inside_the_window_and_roles_merge() -> None:
    store = SyntheticTileStore()
    context = context_for(SH, store)
    assert context is not None
    assert context.zoom == 9
    assert context.bbox == SH.bbox
    assert context.credit == CREDIT
    assert min(store.asked) == (9, 266, 160)
    assert set(context.areas) == {"water", "forest", "builtUp"}
    for role, geometry in context.areas.items():
        assert geometry["type"] in {"Polygon", "MultiPolygon"}, role
        assert "4096" not in json.dumps(geometry["coordinates"])  # off the tile grid
    for lon, lat in _points(context.areas["water"]["coordinates"]):
        assert SH.west - 1e-6 <= lon <= SH.east + 1e-6
        assert SH.south - 1e-6 <= lat <= SH.north + 1e-6
    assert set(context.lines) == {
        "river",
        "trunk",
        "motorway",
        "rail",
        "coast",
        "stateBorder",
        "countryBorder",
    }
    # the sea strip's inner edge, never the window frame
    for line in context.lines["coast"]:
        assert all(abs(lon - SH.west) > 1e-3 for lon, _ in line)
    # the motorway runs through every tile of a row: one line per row, full width
    rows = len({y for _, y in tiles_for(SH, 9)})
    motorways = context.lines["motorway"]
    assert rows - 2 <= len(motorways) <= rows
    assert all(line[0][0] == SH.west and line[-1][0] == SH.east for line in motorways)
    # the capital and the city; the town sits too close to the capital on a
    # 110 px tile, the village and the low town are never asked
    assert [(p.name, p.tier) for p in context.places] == [("Capital", 0), ("Port", 1)]
    wide = context_for(SH, store, pixels=2000)  # a wider card: the town clears it
    assert wide is not None
    assert [p.name for p in wide.places] == ["Capital", "Port", "Mill"]


def test_the_sea_of_stacked_tiles_joins_across_their_seams() -> None:
    """Each tile has sea along its west: a column's strips are one polygon from
    the window's south to its north, on any machine's arithmetic."""
    context = context_for(SH, SyntheticTileStore())
    assert context is not None
    water = context.areas["water"]
    assert water["type"] == "MultiPolygon"
    strips = 0
    for polygon in water["coordinates"]:
        lats = [lat for _, lat in _points(polygon)]
        if max(lats) - min(lats) < 0.2:  # a lake, or a strip the frame cut short
            continue
        strips += 1
        assert min(lats) == SH.south
        assert max(lats) == SH.north
    assert strips >= 2


def test_the_continent_keeps_rivers_and_country_borders_and_its_major_cities() -> None:
    context = context_for(EUROPE, SyntheticTileStore())
    assert context is not None
    assert context.zoom == 5
    assert set(context.lines) == {"river", "coast", "countryBorder"}
    assert context.places
    assert {p.tier for p in context.places} <= {0, 1}


def test_a_missing_tile_is_sea_and_an_unreachable_one_is_no_context() -> None:
    coords = [(9, x, y) for x, y in tiles_for(SH, 9)]
    assert context_for(SH, SyntheticTileStore(missing=frozenset(coords[:10])))
    assert context_for(SH, SyntheticTileStore(broken=frozenset(coords[5:6]))) is None
    bare = context_for(SH, MemoryTileStore({}))
    assert bare is not None
    assert (bare.areas, bare.lines, bare.places) == ({}, {}, [])


def test_a_tile_with_a_truncated_geometry_leaves_the_map_bare() -> None:
    tile = vector_tile_pb2.tile()
    tile.ParseFromString(synthetic_tile())
    for layer in tile.layers:
        for feature in layer.features:
            del feature.geometry[:]
            feature.geometry.append(9)  # a MoveTo with no coordinates
    broken = tile.SerializeToString()
    store = MemoryTileStore({(9, x, y): broken for x, y in tiles_for(SH, 9)})
    assert context_for(SH, store) is None


def test_one_unreachable_tile_ends_the_map_without_waiting_for_the_rest() -> None:
    coords = tiles_for(SH, 9)
    release = threading.Event()
    asked: list[tuple[int, int]] = []

    class Hanging:
        def tile(self, z: int, x: int, y: int) -> bytes | None:
            asked.append((x, y))
            if (x, y) == coords[0]:
                return None
            release.wait(5)
            return synthetic_tile()

    start = time.monotonic()
    try:
        assert context_for(SH, Hanging()) is None
        assert time.monotonic() - start < 2
        assert len(asked) < len(coords)  # queued fetches were dropped
    finally:
        release.set()


def test_the_disk_store_keeps_tiles_and_misses_and_reports_a_dead_server(
    tmp_path: Path,
) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith("/1.pbf"):
            return httpx.Response(404)
        if request.url.path.endswith("/2.pbf"):
            return httpx.Response(500)
        if request.url.path.endswith("/3.pbf"):
            return httpx.Response(200, content=b"\xff\xff\x01garbage")
        if request.url.path.endswith("/4.pbf"):
            return httpx.Response(302, headers={"Location": "http://10.0.0.1/"})
        if request.url.path.endswith("/5.pbf"):
            return httpx.Response(200, content=b"\x00" * (8 * 1024 * 1024 + 1))
        return httpx.Response(200, content=synthetic_tile())

    store = DiskTileStore(tmp_path, "https://tiles.test/build")
    store._client = httpx.Client(transport=httpx.MockTransport(handler))
    assert store.tile(9, 1, 0) == synthetic_tile()
    assert store.tile(9, 1, 0) == synthetic_tile()  # from disk
    assert store.tile(9, 1, 1) == b""
    assert store.tile(9, 1, 1) == b""
    assert store.tile(9, 1, 2) is None
    assert calls == ["/build/9/1/0.pbf", "/build/9/1/1.pbf", "/build/9/1/2.pbf"]
    assert (tmp_path / "9" / "1" / "1.pbf").stat().st_size == 0
    # a body that does not decode, a redirect and an oversized body are kept off disk
    for y in (3, 4, 5):
        assert store.tile(9, 1, y) is None
        assert not (tmp_path / "9" / "1" / f"{y}.pbf").exists()
    assert len(calls) == 6  # the redirect was not followed
    assert not list((tmp_path / "9" / "1").glob("*.part"))

    def dead(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    store._client = httpx.Client(transport=httpx.MockTransport(dead))
    assert store.tile(9, 2, 2) is None
    assert not (tmp_path / "9" / "2").exists()


def test_a_cache_that_cannot_be_written_still_serves_the_fetched_tile(
    tmp_path: Path,
) -> None:
    root = tmp_path / "blocked"
    root.write_bytes(b"")  # a file where the cache dir should be
    store = DiskTileStore(root, "https://tiles.test/build")
    store._client = httpx.Client(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, content=synthetic_tile())
        )
    )
    assert store.tile(9, 1, 0) == synthetic_tile()
    assert root.is_file()


def test_a_feature_with_malformed_tags_still_draws() -> None:
    tile = vector_tile_pb2.tile()
    tile.ParseFromString(synthetic_tile())
    for layer in tile.layers:
        for feature in layer.features:
            if feature.tags:  # a value past the table, then an unpaired key
                feature.tags.extend([feature.tags[0], 10**6, 0])
    odd = tile.SerializeToString()
    store = MemoryTileStore({(9, x, y): odd for x, y in tiles_for(SH, 9)})
    context = context_for(SH, store)
    assert context is not None
    assert "water" in context.areas


TILE = len(synthetic_tile())


def _capped_store(
    root: Path, *, cap: int | None, cap_dir: Path | None = None
) -> tuple[DiskTileStore, list[str]]:
    """A disk store whose server has every tile, and the paths it was asked for."""
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(200, content=synthetic_tile())

    store = DiskTileStore(root, "https://tiles.test/build", cap=cap, cap_dir=cap_dir)
    store._client = httpx.Client(transport=httpx.MockTransport(handler))
    return store, calls


def _aged(folder: Path, count: int, *, size: int = TILE) -> list[Path]:
    """`count` cached files of `size` bytes, oldest first."""
    folder.mkdir(parents=True, exist_ok=True)
    paths = [folder / f"{i}.pbf" for i in range(count)]
    for i, path in enumerate(paths):
        path.write_bytes(b"x" * size)
        os.utime(path, (1000 + i, 1000 + i))
    return paths


def _cached_bytes(folder: Path) -> int:
    return sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())


def test_a_write_over_the_cap_evicts_the_oldest_tiles_down_to_90_percent(
    tmp_path: Path,
) -> None:
    old = _aged(tmp_path / "8" / "0", 10)
    leftover = old[0].rename(old[0].with_suffix(".part"))
    store, _ = _capped_store(tmp_path, cap=10 * TILE)
    assert store.tile(9, 1, 0) == synthetic_tile()
    assert [p.exists() for p in [leftover, *old[1:]]] == [False] * 2 + [True] * 8
    assert (tmp_path / "9" / "1" / "0.pbf").exists()
    assert _cached_bytes(tmp_path) <= 9 * TILE


def test_a_write_under_the_cap_removes_nothing(tmp_path: Path) -> None:
    old = _aged(tmp_path / "8" / "0", 9)
    store, _ = _capped_store(tmp_path, cap=10 * TILE)
    store.tile(9, 1, 0)
    assert all(p.exists() for p in old)


def test_tiles_of_an_earlier_build_are_counted_and_evicted_first(
    tmp_path: Path,
) -> None:
    earlier = _aged(tmp_path / "old-build" / "8" / "0", 10)
    store, _ = _capped_store(tmp_path / "new-build", cap=10 * TILE, cap_dir=tmp_path)
    store.tile(9, 1, 0)
    assert [p.exists() for p in earlier] == [False] * 2 + [True] * 8
    assert (tmp_path / "new-build" / "9" / "1" / "0.pbf").exists()


def test_without_a_cap_nothing_is_removed(tmp_path: Path) -> None:
    old = _aged(tmp_path / "8" / "0", 10)
    store, _ = _capped_store(tmp_path, cap=None)
    store.tile(9, 1, 0)
    assert all(p.exists() for p in old)


def test_an_evicted_tile_is_fetched_again(tmp_path: Path) -> None:
    store, calls = _capped_store(tmp_path, cap=2 * TILE)
    for x in (0, 1, 2):
        store.tile(9, x, 0)
        os.utime(tmp_path / "9" / str(x) / "0.pbf", (1000 + x, 1000 + x))
    assert not (tmp_path / "9" / "0" / "0.pbf").exists()
    assert store.tile(9, 0, 0) == synthetic_tile()
    assert calls.count("/build/9/0/0.pbf") == 2


def test_writes_of_another_replica_are_noticed_after_5_percent_of_the_cap(
    tmp_path: Path,
) -> None:
    store, _ = _capped_store(tmp_path, cap=100 * TILE)
    store.tile(9, 0, 0)
    foreign = _aged(tmp_path / "8" / "0", 100)
    for x in range(1, 5):
        store.tile(9, x, 0)
    assert all(p.exists() for p in foreign)  # the own count is far under the cap
    store.tile(9, 5, 0)
    assert not foreign[0].exists()
    assert _cached_bytes(tmp_path) <= 90 * TILE


@pytest.mark.skipif(os.geteuid() == 0, reason="root deletes from a 500 directory")
def test_a_tile_that_cannot_be_evicted_is_skipped_and_the_fetch_still_serves(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    locked = _aged(tmp_path / "7" / "0", 1)[0]
    old = _aged(tmp_path / "8" / "0", 10)
    os.utime(locked, (1, 1))
    locked.parent.chmod(0o500)
    try:
        store, _ = _capped_store(tmp_path, cap=10 * TILE)
        assert store.tile(9, 1, 0) == synthetic_tile()
    finally:
        locked.parent.chmod(0o700)
    assert locked.exists()
    assert not old[0].exists()
    assert "tile cache eviction failed" in caplog.text


def test_the_app_store_follows_the_setting(tmp_path: Path) -> None:
    assert default_store() is None  # the suite runs without a tile server
    url = "https://tiles.test/planet/2026_pt/"
    settings_override(app={"osm_tiles_url": url, "data_dir": str(tmp_path)})
    assert isinstance(default_store(), DiskTileStore)
    assert tile_cache_dir(url).parent == tmp_path / "cache" / "osm-tiles"
    assert tile_cache_dir(url).name.startswith("2026_pt-")
    # one build name on two hosts keeps two caches
    assert tile_cache_dir(url) != tile_cache_dir("https://other.test/2026_pt")


def test_a_changed_cap_applies_to_the_next_render(tmp_path: Path) -> None:
    app = {"osm_tiles_url": "https://tiles.test/2026_pt", "data_dir": str(tmp_path)}
    settings_override(app=app)
    uncapped_before = default_store()
    settings_override(app={**app, "osm_tiles_cache_cap_bytes": 10 * TILE})
    store = default_store()
    assert store is not uncapped_before
    assert isinstance(store, DiskTileStore)
    store._client = httpx.Client(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, content=synthetic_tile())
        )
    )
    earlier = _aged(tmp_path / "cache" / "osm-tiles" / "earlier" / "8", 10)
    store.tile(9, 1, 0)
    assert not earlier[0].exists()


def _pies() -> ChartPayload:
    pies = [
        GeoPie(bus=b, lon=lon, lat=lat, slices=[PieSlice(carrier="wind", value=1.0)])
        for b, lon, lat in (("a", 8.0, 54.0), ("b", 10.0, 54.5))
    ]
    return ChartPayload(data=GeoData(pies=pies), unit="MW")


def test_a_capacity_map_gets_the_ground_of_its_framed_window() -> None:
    payload = with_ground(_pies(), SyntheticTileStore())
    assert payload.ground is not None
    assert (
        payload.ground.bbox
        == pie_window(_pies().data).bbox
        == (
            6.5,
            53.0,
            11.5,
            55.5,
        )
    )
    assert payload.notes == []


def test_an_input_map_gets_the_ground_of_its_bbox() -> None:
    data = GeometryData(
        geometry="point", features=[], name="sites", key="k", bbox=SH.bbox
    )
    payload = with_ground(ChartPayload(data=data), SyntheticTileStore())
    assert payload.ground is not None
    assert payload.ground.bbox == SH.bbox


def test_no_map_no_store_or_no_server_leaves_the_payload_bare() -> None:
    table = ChartPayload(data=TableData(columns=[], rows=[], encoding={}))
    assert with_ground(table, SyntheticTileStore()) is table
    assert with_ground(_pies()).ground is None  # the suite has no tile store
    window = pie_window(_pies().data)
    zoom = zoom_for(window)
    broken = SyntheticTileStore(
        broken=frozenset((zoom, x, y) for x, y in tiles_for(window, zoom))
    )
    offline = with_ground(_pies(), broken)
    assert offline.ground is None
    assert offline.notes == [OFFLINE_NOTE]
    assert "ground" not in offline.model_dump()


def test_a_payload_the_cache_may_not_keep_is_computed_again(tmp_path: Path) -> None:
    computed: list[int] = []

    def compute(_bound: Bound) -> ChartPayload:
        computed.append(1)
        return _pies()

    source = tmp_path / "x.csv"
    source.write_bytes(b"x")

    for _ in range(2):
        cache.cached_payload(
            {"x": "offline"},
            file_bound({"x.csv": source}),
            compute,
            keep=lambda _: False,
            model=ChartPayload,
            prefix="chart",
        )
    assert len(computed) == 2
