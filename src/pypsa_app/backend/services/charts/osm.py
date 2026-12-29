"""The OpenStreetMap context under a chart map.

It covers water, land cover, rivers, roads, rail, the coast, borders and towns.

Read from a pinned OpenMapTiles vector tile build (`settings.osm_tiles_url`),
one zoom per window scale, decoded tile by tile, clipped to the window, merged
per role and simplified to the card's pixel, so the same layers read at
continent, country and region scale. Tiles are kept on disk under the data
dir. A tile server that cannot be reached leaves a map without context, never
a failed chart: `with_ground` notes it and the payload is not cached.
"""

from __future__ import annotations

import hashlib
import logging
import math
import os
import re
import tempfile
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

import httpx
import numpy as np
import shapely
from google.protobuf.message import DecodeError
from mapbox_vector_tile.decoder import TileData
from mapbox_vector_tile.Mapbox import vector_tile_pb2 as vector_tile

from pypsa_app.backend.schemas.chart_inputs import (
    GeometryData,
    GridData,
    MapContext,
    MapPlace,
)
from pypsa_app.backend.schemas.charts import GeoData
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping

    from pypsa_app.backend.schemas.chart_inputs import Bbox
    from pypsa_app.backend.schemas.charts import ChartPayload

__all__ = [
    "CREDIT",
    "OFFLINE_NOTE",
    "DiskTileStore",
    "MemoryTileStore",
    "TileStore",
    "context_for",
    "default_store",
    "pie_window",
    "tile_cache_dir",
    "tiles_for",
    "with_ground",
    "zoom_for",
]

log = logging.getLogger(__name__)

USER_AGENT = "pypsa-app chart maps (https://github.com/lkslab/pypsa-app)"
OFFLINE_NOTE = "drawn without map context: the tile server was not reachable"
# OpenMapTiles' schema over OpenStreetMap data, served by OpenFreeMap: the ODbL
# and OpenFreeMap ask all three credited on the map.
CREDIT = "OpenFreeMap © OpenMapTiles © OpenStreetMap contributors"
_TIMEOUT = 10.0
# every tile of one map, fetched in parallel, or the map stays bare
_DEADLINE = 20.0
# a dense z14 OpenMapTiles tile is under 2 MB
_MAX_TILE_BYTES = 8 * 1024 * 1024
# an eviction goes this far under the cap, so the next write does not evict again
_EVICT_TO = 0.9
# recounting after this share of the cap in own writes bounds how far api replicas
# on one disk overshoot
_RESCAN_AFTER = 0.05
_WORKERS = 8
# More tiles than this and the window steps one zoom out.
_MAX_TILES = 100
# The window widths (degrees) at which a scale starts, and its zoom.
_ZOOMS: tuple[tuple[float, int], ...] = ((15.0, 5), (6.0, 7), (0.0, 9))
_MIN_ZOOM = 3
_MAX_LAT = 85.0511
_DECIMALS = 4
_GRID = 10.0**-_DECIMALS
# The card width the context is simplified for.
_PIXELS = 704
# A capacity map's window: the buses' extent with this share of it, at least
# these degrees, on every side (as the client's `pieBbox`).
_PAD_SHARE = 0.15
_MIN_PAD_LON = 1.5
_MIN_PAD_LAT = 1.0

Properties = dict[str, Any]


def _by_class(*classes: str) -> Callable[[Properties], bool]:
    kept = frozenset(classes)
    return lambda props: props.get("class") in kept


def _rail(props: Properties) -> bool:
    return props.get("class") == "rail" and props.get("subclass") in (None, "rail")


def _border(level: int) -> Callable[[Properties], bool]:
    return lambda props: props.get("admin_level") == level and not props.get("maritime")


# Which tile layer, picked how, each role draws (OpenMapTiles schema).
_AREAS: dict[str, tuple[str, Callable[[Properties], bool]]] = {
    "water": ("water", _by_class("ocean", "lake", "river", "pond", "dock")),
    "forest": ("landcover", _by_class("wood")),
    "builtUp": (
        "landuse",
        _by_class(
            "residential",
            "suburb",
            "neighbourhood",
            "quarter",
            "industrial",
            "commercial",
            "retail",
        ),
    ),
}
# The sea alone, whose edge is the coast: the borders stop at the shore.
_OCEAN = ("water", _by_class("ocean"))
_LINES: dict[str, tuple[str, Callable[[Properties], bool]]] = {
    "river": ("waterway", _by_class("river", "canal")),
    "trunk": ("transportation", _by_class("trunk", "primary")),
    "motorway": ("transportation", _by_class("motorway")),
    "rail": ("transportation", _rail),
    "stateBorder": ("boundary", _border(4)),
    "countryBorder": ("boundary", _border(2)),
}
# The lines each scale draws: a region every road and the rail, a country its
# motorways and state borders, the continent its rivers and country borders.
_LINES_AT: dict[int, frozenset[str]] = {
    9: frozenset(_LINES),
    7: frozenset({"river", "motorway", "stateBorder", "countryBorder"}),
    5: frozenset({"river", "countryBorder"}),
}
# No area role carries more vertices than this; it is coarsened in steps up to
# a tolerance of this many pixels.
_MAX_AREA_VERTICES = 20_000
_MAX_AREA_TOLERANCE = 4.0
_COARSEN = 1.6
# Per scale: the area simplification tolerance and the smallest part kept, in
# card pixels. A country's forests are a texture, not a thousand copses.
_AREA_DETAIL_AT: dict[int, tuple[float, float]] = {
    9: (0.5, 4.0),
    7: (1.2, 10.0),
    5: (1.2, 10.0),
}
# The feature keys the picks and labels read.
_KEYS = frozenset(
    {
        "class",
        "subclass",
        "admin_level",
        "maritime",
        "name",
        "name:latin",
        "rank",
        "capital",
    }
)
# The towns worth a label per zoom: (class, the lowest rank kept; rank 1 is the
# most important). A city with no rank is kept, and so is a country's capital.
_PLACES: dict[int, tuple[tuple[str, int], ...]] = {
    5: (("city", 4),),
    7: (("city", 9),),
    9: (("city", 99), ("town", 11)),
}
# No map labels more towns than this; the weightiest stay, and none closer
# than this many card pixels to a weightier one.
_MAX_PLACES_AT: dict[int, int] = {5: 16, 7: 28, 9: 32}
_PLACE_SPACING = 44.0
_COUNTRY_CAPITAL = 2
_MAJOR_CITY_RANK = 4


@dataclass(frozen=True)
class Window:
    """A lon/lat frame in degrees."""

    west: float
    south: float
    east: float
    north: float

    @property
    def width(self) -> float:
        return self.east - self.west

    @property
    def aspect_scale(self) -> float:
        """Degrees of longitude shrink with latitude by the cosine of the middle."""
        return math.cos(math.radians((self.south + self.north) / 2))

    @property
    def bbox(self) -> Bbox:
        return (self.west, self.south, self.east, self.north)


@dataclass(frozen=True)
class _Place:
    name: str
    lon: float
    lat: float
    city: bool
    rank: int | None
    capital: bool

    @property
    def tier(self) -> int:
        """0 a capital, 1 a major city, 2 a city, 3 a town."""
        if self.capital:
            return 0
        if self.city:
            return 1 if self.rank is not None and self.rank <= _MAJOR_CITY_RANK else 2
        return 3

    def order(self) -> tuple[int, int, str]:
        return (self.tier, self.rank if self.rank is not None else 99, self.name)


class TileStore(Protocol):
    """Where tiles come from.

    Bytes, `b""` for a tile that does not exist, None when the store cannot say (the
    server is unreachable).
    """

    def tile(self, z: int, x: int, y: int) -> bytes | None: ...


class MemoryTileStore:
    """Tiles held in memory: tests and gallery cases."""

    def __init__(self, tiles: Mapping[tuple[int, int, int], bytes]) -> None:
        self._tiles = dict(tiles)

    def tile(self, z: int, x: int, y: int) -> bytes | None:
        return self._tiles.get((z, x, y), b"")


class DiskTileStore:
    """Tiles fetched from `url` (`{url}/{z}/{x}/{y}.pbf`) and kept under `root`.

    A 404 is kept as an empty file so it is asked once. Only a tile that
    decodes and fits `_MAX_TILE_BYTES` is kept, so the disk holds no bad tile.
    With a `cap`, the files under `cap_dir` (`root` by default) are held to it,
    the oldest by modification time going first.
    """

    def __init__(
        self,
        root: Path,
        url: str,
        *,
        cap: int | None = None,
        cap_dir: Path | None = None,
    ) -> None:
        self._root = root
        self._cap = cap
        self._cap_dir = cap_dir or root
        self._lock = threading.Lock()
        # None until the first scan
        self._total: int | None = None
        self._written = 0
        self._url = url.rstrip("/")
        # no redirects: the request stays on the configured host
        self._client = httpx.Client(
            timeout=_TIMEOUT, headers={"User-Agent": USER_AGENT}
        )

    def tile(self, z: int, x: int, y: int) -> bytes | None:
        path = self._root / str(z) / str(x) / f"{y}.pbf"
        try:
            return path.read_bytes()
        except FileNotFoundError:
            pass
        except OSError:
            log.warning(
                "tile cache unreadable", extra={"path": str(path)}, exc_info=True
            )
        url = f"{self._url}/{z}/{x}/{y}.pbf"
        data = self._fetch(url)
        if data is None:
            return None
        partial: Path | None = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            # a unique name per writer: concurrent renders miss the same tile
            with tempfile.NamedTemporaryFile(
                dir=path.parent, suffix=".part", delete=False
            ) as handle:
                partial = Path(handle.name)
                handle.write(data)
            partial.replace(path)
            self._account(len(data))
        except OSError:
            # the cache is best-effort: the fetched tile still draws
            log.warning(
                "tile cache write failed", extra={"path": str(path)}, exc_info=True
            )
            if partial is not None:
                partial.unlink(missing_ok=True)
        return data

    def _account(self, size: int) -> None:
        """Count a written tile, and evict when the folder is over the cap."""
        if self._cap is None:
            return
        with self._lock:
            if self._total is not None:
                self._total += size
                self._written += size
                if (
                    self._total <= self._cap
                    and self._written < self._cap * _RESCAN_AFTER
                ):
                    return
            self._total = self._rescan(self._cap)
            self._written = 0

    def _rescan(self, cap: int) -> int:
        """Return the folder's size, after evicting it down when it is over `cap`."""
        files = []
        for folder, _, names in os.walk(self._cap_dir, onerror=_scan_failed):
            for name in names:
                path = Path(folder, name)
                try:
                    stat = path.stat()
                except OSError as error:
                    _scan_failed(error)
                    continue
                files.append((stat.st_mtime, stat.st_size, path))
        total = sum(size for _, size, _ in files)
        if total <= cap:
            return total
        for _, size, path in sorted(files):
            if total <= cap * _EVICT_TO:
                break
            try:
                path.unlink(missing_ok=True)
            except OSError:
                log.warning(
                    "tile cache eviction failed",
                    extra={"path": str(path)},
                    exc_info=True,
                )
                continue
            total -= size
        return total

    def _fetch(self, url: str) -> bytes | None:
        """Return the tile at `url`, `b""` for a 404, None when it cannot be had."""
        try:
            with self._client.stream("GET", url) as response:
                if response.status_code == httpx.codes.NOT_FOUND:
                    return b""
                if not response.is_success:
                    log.warning(
                        "tile fetch refused",
                        extra={"url": url, "status": response.status_code},
                    )
                    return None
                chunks, size = [], 0
                for chunk in response.iter_bytes():
                    size += len(chunk)
                    if size > _MAX_TILE_BYTES:
                        log.warning("tile over the size cap", extra={"url": url})
                        return None
                    chunks.append(chunk)
        except (httpx.HTTPError, httpx.InvalidURL):
            log.warning("tile fetch failed", extra={"url": url}, exc_info=True)
            return None
        data = b"".join(chunks)
        try:
            vector_tile.tile().ParseFromString(data)  # ty: ignore[missing-attribute]
        except DecodeError:
            log.warning("tile does not decode", extra={"url": url})
            return None
        return data


def _scan_failed(error: OSError) -> None:
    """Log a path the cache scan cannot read, unless it vanished."""
    if not isinstance(error, FileNotFoundError):
        log.warning(
            "tile cache scan failed",
            extra={"path": str(error.filename)},
            exc_info=error,
        )


def tile_cache_dir(url: str) -> Path:
    """Where the tiles of `url`'s build are kept.

    That is a folder named by the build and a hash of the whole url, so two hosts with
    one build name never mix.
    """
    build = re.sub(r"[^A-Za-z0-9_.-]", "_", url.rstrip("/").rsplit("/", 1)[-1])
    digest = hashlib.sha256(url.rstrip("/").encode()).hexdigest()[:12]
    return settings.data_dir_path / "cache" / "osm-tiles" / f"{build}-{digest}"


@lru_cache(maxsize=4)
def _disk_store(root: Path, url: str, cap: int | None) -> DiskTileStore:
    """One store, and so one connection pool, per build, data dir and cap."""
    # the parent holds every build's folder, so earlier pins count and go too
    return DiskTileStore(root, url, cap=cap, cap_dir=root.parent)


def default_store() -> TileStore | None:
    """Return the app's tile store, None when the setting leaves the maps bare."""
    url = settings.app.osm_tiles_url.strip()
    if url.lower() in ("", "none"):
        return None
    return _disk_store(tile_cache_dir(url), url, settings.app.osm_tiles_cache_cap_bytes)


def _tile_x(lon: float, zoom: int) -> int:
    return int((lon + 180.0) / 360.0 * 2**zoom)


def _tile_y(lat: float, zoom: int) -> int:
    rad = math.radians(max(-_MAX_LAT, min(_MAX_LAT, lat)))
    inner = math.tan(rad) + 1.0 / math.cos(rad)
    return int((1.0 - math.log(inner) / math.pi) / 2.0 * 2**zoom)


def _lon_of(x: float, zoom: int) -> float:
    return x / 2.0**zoom * 360.0 - 180.0


def _lat_of(y: float, zoom: int) -> float:
    merc = math.pi - 2.0 * math.pi * y / 2**zoom
    return float(math.degrees(math.atan(math.sinh(merc))))


def _merged(polygons: list[Any]) -> Any:
    """Return the polygons' union on the output grid.

    A tile's edge is computed once for its box and once for its geometry, and
    the two differ in the last bit on some machines. On the grid both land on
    the same point, so neighbouring tiles always join along their seam.
    """
    valid = shapely.make_valid(np.asarray(polygons, dtype=object))
    return shapely.union_all(valid, grid_size=_GRID)


def tiles_for(window: Window, zoom: int) -> list[tuple[int, int]]:
    """Return the `(x, y)` tiles covering `window` at `zoom`."""
    last = 2**zoom - 1
    xs = range(
        max(0, _tile_x(window.west, zoom)), min(last, _tile_x(window.east, zoom)) + 1
    )
    ys = range(
        max(0, _tile_y(window.north, zoom)),
        min(last, _tile_y(window.south, zoom)) + 1,
    )
    return [(x, y) for x in xs for y in ys]


def zoom_for(window: Window) -> int:
    """Return the zoom a window reads at: region, country or continent.

    It steps out while the window would take more tiles than `_MAX_TILES`.
    """
    zoom = next(z for width, z in _ZOOMS if window.width >= width)
    while zoom > _MIN_ZOOM and len(tiles_for(window, zoom)) > _MAX_TILES:
        zoom -= 1
    return zoom


def _at_scale[T](table: dict[int, T], zoom: int) -> T:
    """Return the table's entry for `zoom`'s scale: the nearest key at or below it."""
    return table[max((z for z in table if z <= zoom), default=min(table))]


class _Tile:
    """One decoded tile: its features by layer, in lon/lat, clipped to `box`.

    Reads the protobuf layers directly so a layer's geometry is parsed only
    for the features picked: a z9 tile carries tens of thousands of farmland
    patches the map never draws.
    """

    def __init__(self, data: bytes, zoom: int, x: int, y: int, box: Window) -> None:
        self._data = TileData(data, default_options={"y_coord_down": True})
        self._zoom, self._x, self._y, self._box = zoom, x, y, box

    def _convert(self, extent: int) -> Callable[[Any], Any]:
        n = 2**self._zoom
        x, y = self._x, self._y

        def convert(coords: Any) -> Any:
            tx = x + coords[:, 0] / extent
            ty = y + coords[:, 1] / extent
            lon = tx / n * 360.0 - 180.0
            lat = np.degrees(np.arctan(np.sinh(np.pi - 2.0 * np.pi * ty / n)))
            return np.column_stack([lon, lat])

        return convert

    def _picked(
        self, layer: str, pick: Callable[[Properties], bool]
    ) -> Iterator[tuple[Properties, Any]]:
        for found in self._data.tile.layers:
            if found.name != layer:
                continue
            convert = self._convert(found.extent)
            keys, values = found.keys, found.values
            wanted = {i for i, key in enumerate(keys) if key in _KEYS}
            for feature in found.features:
                tags = feature.tags
                props = {
                    keys[k]: self._data.parse_value(values[v])
                    # a malformed tag (unpaired key, value out of range) is dropped
                    for k, v in zip(tags[::2], tags[1::2], strict=False)
                    if k in wanted and v < len(values)
                }
                if not pick(props):
                    continue
                geojson = self._data.parse_geometry(
                    geom=feature.geometry,
                    ftype=feature.type,
                    extent=found.extent,
                    y_coord_down=True,
                    transformer=None,
                )
                yield props, shapely.transform(shapely.geometry.shape(geojson), convert)

    def geometries(
        self, layer: str, pick: Callable[[Properties], bool], tolerance: float
    ) -> list[Any]:
        """Return the picked features' geometries inside the box.

        They are simplified to `tolerance`.
        """
        found: list[Any] = []
        b = self._box
        for _, geometry in self._picked(layer, pick):
            try:
                valid = (
                    shapely.make_valid(geometry)
                    if geometry.geom_type in ("Polygon", "MultiPolygon")
                    else geometry
                )
                clipped = shapely.clip_by_rect(valid, b.west, b.south, b.east, b.north)
            except shapely.errors.GEOSException:
                # a degenerate ring in the tile (three points): nothing to draw
                continue
            if clipped.is_empty:
                continue
            found.append(shapely.simplify(clipped, tolerance, preserve_topology=True))
        return found

    def places(self, kept: tuple[tuple[str, int], ...]) -> Iterator[_Place]:
        def pick(props: Properties) -> bool:
            if not props.get("name"):
                return False
            rank = props.get("rank")
            if (
                props.get("class") == "city"
                and props.get("capital") == _COUNTRY_CAPITAL
            ):
                return True
            return any(
                props.get("class") == kind and (rank is None or int(rank) <= lowest)
                for kind, lowest in kept
            )

        b = self._box
        for props, point in self._picked("place", pick):
            if (
                point.geom_type == "Point"
                and b.west <= point.x <= b.east
                and b.south <= point.y <= b.north
            ):
                # the Latin spelling where the local one is in another script
                name = str(props.get("name:latin") or props["name"]).strip()
                rank = props.get("rank")
                yield _Place(
                    name,
                    point.x,
                    point.y,
                    city=props.get("class") == "city",
                    rank=int(rank) if rank is not None else None,
                    capital=props.get("capital") == _COUNTRY_CAPITAL,
                )


@dataclass
class _Found:
    """What one tile contributes, by role."""

    areas: dict[str, list[Any]] = field(default_factory=dict)
    lines: dict[str, list[Any]] = field(default_factory=dict)
    ocean: list[Any] = field(default_factory=list)
    places: list[_Place] = field(default_factory=list)


class _Collector:
    """Gathers one window's features over its tiles, then merges per role."""

    def __init__(self, window: Window, zoom: int, pixels: int) -> None:
        self._window = window
        self._zoom = zoom
        self._kept = _at_scale(_PLACES, zoom)
        self._limit = _at_scale(_MAX_PLACES_AT, zoom)
        pixel = window.width / pixels
        self._pixel = pixel
        self._tolerance = pixel / 2
        area_tolerance, smallest = _at_scale(_AREA_DETAIL_AT, zoom)
        self._area_tolerance = area_tolerance * pixel
        self._min_area = (smallest * pixel) ** 2
        self._min_length = 4 * pixel
        self._areas: dict[str, list[Any]] = defaultdict(list)
        self._lines: dict[str, list[Any]] = defaultdict(list)
        self._ocean: list[Any] = []
        self._places: dict[str, _Place] = {}
        self._line_roles = [r for r in _LINES if r in _at_scale(_LINES_AT, zoom)]

    def _box(self, x: int, y: int) -> Window | None:
        w, z = self._window, self._zoom
        box = Window(
            max(w.west, _lon_of(x, z)),
            max(w.south, _lat_of(y + 1, z)),
            min(w.east, _lon_of(x + 1, z)),
            min(w.north, _lat_of(y, z)),
        )
        return box if box.west < box.east and box.south < box.north else None

    def read(self, x: int, y: int, data: bytes) -> _Found:
        """One tile's features by role; safe to run in a worker thread."""
        found = _Found()
        box = self._box(x, y)
        if box is None:
            return found
        tile = _Tile(data, self._zoom, x, y, box)
        for role, (layer, pick) in _AREAS.items():
            found.areas[role] = tile.geometries(layer, pick, self._area_tolerance)
        # unsimplified: two tiles' pieces must meet exactly, or the seam between
        # them shows up as a hairline of coast across the open sea
        found.ocean = tile.geometries(*_OCEAN, 0.0)
        for role in self._line_roles:
            layer, pick = _LINES[role]
            found.lines[role] = tile.geometries(layer, pick, self._tolerance)
        found.places = list(tile.places(self._kept))
        return found

    def add(self, found: _Found) -> None:
        for role, geometries in found.areas.items():
            self._areas[role].extend(geometries)
        self._ocean.extend(found.ocean)
        for role, geometries in found.lines.items():
            self._lines[role].extend(geometries)
        # a town in two tiles' buffers is one town
        for place in found.places:
            self._places.setdefault(place.name, place)

    def _area(self, geometries: list[Any]) -> dict[str, Any] | None:
        parts = [
            p
            for g in geometries
            for p in shapely.get_parts(g)
            if p.geom_type == "Polygon"
        ]
        if not parts:
            return None
        merged = _merged(parts)
        tolerance = self._area_tolerance
        merged = shapely.simplify(merged, tolerance, preserve_topology=True)
        # a wooded region's edges are fractal: coarsen until the role fits its budget
        while (
            shapely.get_num_coordinates(merged) > _MAX_AREA_VERTICES
            and tolerance < _MAX_AREA_TOLERANCE * self._pixel
        ):
            tolerance *= _COARSEN
            merged = shapely.simplify(merged, tolerance, preserve_topology=True)
        kept = [
            p
            for p in shapely.get_parts(merged)
            if p.geom_type == "Polygon" and p.area >= self._min_area
        ]
        if not kept:
            return None
        geometry = shapely.multipolygons(kept) if len(kept) > 1 else kept[0]
        geometry = shapely.set_precision(geometry, 10**-_DECIMALS, mode="pointwise")
        return dict(shapely.geometry.mapping(geometry))

    def _polylines(self, geometries: list[Any]) -> list[list[list[float]]]:
        parts = [
            p
            for g in geometries
            for p in shapely.get_parts(g)
            if p.geom_type == "LineString"
        ]
        if not parts:
            return []
        # union nodes the overlaps between tiles, line_merge joins the pieces
        merged = shapely.line_merge(shapely.union_all(parts, grid_size=_GRID))
        merged = shapely.simplify(merged, self._tolerance, preserve_topology=False)
        lines: list[list[list[float]]] = []
        for part in shapely.get_parts(merged):
            if part.geom_type != "LineString" or part.length < self._min_length:
                continue
            coords = shapely.get_coordinates(part).round(_DECIMALS).tolist()
            if len(coords) > 1:
                lines.append(coords)
        return lines

    def _spread(self, ordered: list[_Place]) -> list[_Place]:
        """Return the weightiest places, each clear of the ones kept before it.

        It stops at the scale's count.
        """
        lon_px = self._pixel
        lat_px = self._pixel * self._window.aspect_scale
        kept: list[_Place] = []
        for place in ordered:
            if len(kept) >= self._limit:
                break
            if all(
                math.hypot((place.lon - k.lon) / lon_px, (place.lat - k.lat) / lat_px)
                >= _PLACE_SPACING
                for k in kept
            ):
                kept.append(place)
        return kept

    def _coast(self) -> list[Any]:
        """Return the sea's edge inside the window.

        That is the merged ocean's boundary less the window frame it was clipped to.
        """
        parts = [
            p
            for g in self._ocean
            for p in shapely.get_parts(g)
            if p.geom_type == "Polygon"
        ]
        if not parts:
            return []
        sea = _merged(parts)
        w = self._window
        frame = shapely.box(w.west, w.south, w.east, w.north).exterior
        edge = shapely.boundary(sea).difference(frame.buffer(2 * self._tolerance))
        return [edge] if not edge.is_empty else []

    def context(self) -> MapContext:
        areas = {
            role: geometry
            for role, found in self._areas.items()
            if (geometry := self._area(found)) is not None
        }
        lines = {
            role: polylines
            for role, found in self._lines.items()
            if (polylines := self._polylines(found))
        }
        if coast := self._polylines(self._coast()):
            lines["coast"] = coast
        places = self._spread(sorted(self._places.values(), key=_Place.order))
        return MapContext.model_validate(
            {
                "bbox": self._window.bbox,
                "zoom": self._zoom,
                "areas": areas,
                "lines": lines,
                "places": [
                    MapPlace(
                        name=p.name,
                        lon=round(p.lon, _DECIMALS),
                        lat=round(p.lat, _DECIMALS),
                        tier=p.tier,
                    )
                    for p in places
                ],
                "credit": CREDIT,
            }
        )


def context_for(
    window: Window, store: TileStore, *, pixels: int = _PIXELS
) -> MapContext | None:
    """Return the context of `window` from `store`.

    It is fitted to a card `pixels` wide; None when any tile could not be had.
    """
    zoom = zoom_for(window)
    coords = tiles_for(window, zoom)
    workers = max(1, min(_WORKERS, len(coords)))
    collector = _Collector(window, zoom, pixels)
    pool = ThreadPoolExecutor(max_workers=workers)
    try:
        futures = {pool.submit(store.tile, zoom, x, y): (x, y) for x, y in coords}
        blobs: dict[tuple[int, int], bytes] = {}
        try:
            for done in as_completed(futures, timeout=_DEADLINE):
                blob = done.result()
                if blob is None:
                    return None
                blobs[futures[done]] = blob
        except TimeoutError:
            log.warning("tile fetch over the deadline", extra={"zoom": zoom})
            return None
        # decoding and clipping release the GIL in GEOS and protobuf: read in parallel
        present = [(c, blobs[c]) for c in coords if blobs[c]]
        try:
            for found in pool.map(
                lambda cb: collector.read(cb[0][0], cb[0][1], cb[1]), present
            ):
                collector.add(found)
        # a malformed tile leaves the map bare, never fails the chart
        except Exception:
            log.warning("tile does not read", extra={"zoom": zoom}, exc_info=True)
            return None
    finally:
        # on failure, drop queued fetches and leave in-flight ones to their timeout
        pool.shutdown(wait=False, cancel_futures=True)
    return collector.context()


def pie_window(data: GeoData) -> Window:
    """Return a capacity map's window.

    That is its buses' extent with a margin, as the client frames it, so the context
    and the pies line up.
    """
    lons = [p.lon for p in data.pies]
    lats = [p.lat for p in data.pies]
    west, east, south, north = min(lons), max(lons), min(lats), max(lats)
    pad_lon = max(_MIN_PAD_LON, (east - west) * _PAD_SHARE)
    pad_lat = max(_MIN_PAD_LAT, (north - south) * _PAD_SHARE)
    return Window(
        math.floor((west - pad_lon) * 100) / 100,
        math.floor((south - pad_lat) * 100) / 100,
        math.ceil((east + pad_lon) * 100) / 100,
        math.ceil((north + pad_lat) * 100) / 100,
    )


def _window_of(payload: ChartPayload) -> Window | None:
    data = payload.data
    if isinstance(data, GeoData):
        return pie_window(data) if data.pies else None
    if isinstance(data, GridData | GeometryData):
        return Window(*data.bbox)
    return None


def with_ground(payload: ChartPayload, store: TileStore | None = None) -> ChartPayload:
    """Return `payload` with the OpenStreetMap context of its map.

    The context comes from `store` or the app's; the payload is unchanged for a chart
    that is no map or without a tile store, with `OFFLINE_NOTE` when a tile could not
    be had.
    """
    window = _window_of(payload)
    if window is None or window.width <= 0:
        return payload
    store = store or default_store()
    if store is None:
        return payload
    context = context_for(window, store)
    if context is None:
        return payload.model_copy(update={"notes": [*payload.notes, OFFLINE_NOTE]})
    return payload.model_copy(update={"ground": context})
