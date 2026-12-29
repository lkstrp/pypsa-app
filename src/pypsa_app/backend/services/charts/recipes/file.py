"""File recipes, the one default figure of a project file.

The model's input card comes first; a file no card draws falls to its kind.
"""

from __future__ import annotations

from dataclasses import replace
from math import prod
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Final

import numpy as np

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.catalogue import CatalogueEntry
from pypsa_app.backend.schemas.limits import NAME_MAX
from pypsa_app.backend.services.charts.inputs.kinds import (
    COORDINATE_PAIRS,
    CSV,
    MAX_BLOCK_BYTES,
    MAX_LAT,
    MAX_LON,
    NETCDF,
    RASTER,
    VECTOR,
    X_DIMS,
    Y_DIMS,
)
from pypsa_app.backend.services.charts.recipes.paths import (
    Folders,
    Resolved,
    build_definition,
    fill,
    path_values,
)
from pypsa_app.backend.services.charts.recipes.types import Recipe

if TYPE_CHECKING:
    from collections.abc import Callable

    from knowledge import BoardSlot, InputFile
    from pypsa_app.backend.schemas.catalogue import SkipReason
    from pypsa_app.backend.schemas.chart_inputs import (
        CoordRange,
        CsvColumn,
        CsvDescription,
        FileDescription,
        NetcdfDescription,
        NetcdfVariable,
        RasterDescription,
        VectorDescription,
    )
    from pypsa_app.backend.schemas.charts import ChartDefinition
    from pypsa_app.backend.services.charts.recipes.types import FileSubject

__all__ = ["FILE", "file_outcomes", "file_title"]

# Above these, one click would load too much into the api process.
MAX_TABLE_BYTES: Final = 256 * 1024 * 1024
MAX_GRID_VALUES: Final = 100_000_000
MAX_BAND_BYTES: Final = 512 * 1024 * 1024  # the warp holds the whole band
MAX_BARS: Final = 50
_READABLE: Final = NETCDF | RASTER | VECTOR | CSV
_DRAWABLE: Final = frozenset({"int", "float", "bool"})
_COORDINATES: Final = frozenset(name for pair in COORDINATE_PAIRS for name in pair)


def _suffix(path: str) -> str:
    return PurePosixPath(path).suffix.lower()


def _nameable(name: str) -> bool:
    """Whether a chart query can hold `name`, which comes from the file."""
    return len(name) <= NAME_MAX


def _chart(
    subject: FileSubject, source: str, query: dict[str, Any], form: str | None = None
) -> ChartDefinition:
    # Deferred, the source registry reaches the chart profile, which imports us.
    from pypsa_app.backend.services.charts.definition import (  # noqa: PLC0415
        parse_definition,
    )

    raw: dict[str, Any] = {"source": source, "files": [subject.path], "query": query}
    if form is not None:
        raw["form"] = form
    return parse_definition(raw)


def _spans(extent: CoordRange | CsvColumn | None, limit: float) -> bool:
    """Whether `extent` is numeric and within ±`limit`."""
    return (
        extent is not None
        and isinstance(extent.min, float)
        and isinstance(extent.max, float)
        and max(abs(extent.min), abs(extent.max)) <= limit
    )


def _is_lonlat(description: NetcdfDescription, variable: NetcdfVariable) -> bool:
    # The first dimension of each name, as the grid source picks it.
    x = next((d for d in variable.dims if d in X_DIMS), None)
    y = next((d for d in variable.dims if d in Y_DIMS), None)
    return (
        x is not None
        and y is not None
        and _spans(description.coords.get(x), MAX_LON)
        and _spans(description.coords.get(y), MAX_LAT)
    )


def _is_gridded(description: NetcdfDescription, variable: NetcdfVariable) -> bool:
    return (
        variable.dtype in _DRAWABLE
        and _nameable(variable.name)
        and _is_lonlat(description, variable)
    )


def _grid(
    subject: FileSubject, description: NetcdfDescription
) -> ChartDefinition | SkipReason:
    variable = next(
        (v for v in description.variables if _is_gridded(description, v)), None
    )
    if variable is None:
        return "NOTHING_TO_DRAW"
    # Drawing reads every dimension coordinate of the file, not only the variable's.
    largest = max(c.size for c in description.coords.values())
    if max(prod(variable.shape), largest) > MAX_GRID_VALUES:
        return "TOO_LARGE"
    query: dict[str, Any] = {"variable": variable.name}
    if "time" in variable.dims:
        query["reduce"] = {"time": "mean"}
    return _chart(subject, "grid", query)


def _raster(
    subject: FileSubject, description: RasterDescription
) -> ChartDefinition | SkipReason:
    pixels = description.width * description.height
    band_bytes = pixels * np.dtype(description.dtype).itemsize
    if description.block_bytes > MAX_BLOCK_BYTES or band_bytes > MAX_BAND_BYTES:
        return "TOO_LARGE"
    return _chart(subject, "grid", {"band": 1})


def _only(description: VectorDescription, kind: str) -> bool:
    """Whether every geometry is a `kind` or a Multi`kind`, placed in lon/lat."""
    if description.bbox is None:
        return False
    west, south, east, north = description.bbox
    if max(abs(west), abs(east)) > MAX_LON or max(abs(south), abs(north)) > MAX_LAT:
        return False
    types = set(description.geometry_types)
    return bool(types) and types <= {kind, f"Multi{kind}"}


def _geometry(subject: FileSubject, form: str, value: str | None) -> ChartDefinition:
    query = {} if value is None else {"value": value}
    return _chart(subject, "geometry", query, form)


def _polygons(
    subject: FileSubject, description: VectorDescription
) -> ChartDefinition | SkipReason:
    if not _only(description, "Polygon"):
        return "NOTHING_TO_DRAW"
    return _chart(subject, "geometry", {"measure": "area"}, "choropleth")


def _numbers(description: CsvDescription) -> list[str]:
    """Return the columns holding numbers, without a pandas index."""
    return [
        c.name
        for c in description.columns
        if c.min is not None and not c.name.startswith("Unnamed:") and _nameable(c.name)
    ]


def _value(names: list[str]) -> str | None:
    return next(
        (n for n in names if n.lower() not in _COORDINATES and _nameable(n)), None
    )


def _csv_points(
    subject: FileSubject, description: CsvDescription
) -> ChartDefinition | SkipReason:
    lowered = {c.name.lower(): c for c in description.columns}
    # The first pair present, as the geometry source picks it.
    pair = next(
        (p for p in COORDINATE_PAIRS if p[0] in lowered and p[1] in lowered), None
    )
    if (
        pair is None
        or not _spans(lowered[pair[0]], MAX_LON)
        or not _spans(lowered[pair[1]], MAX_LAT)
    ):
        return "NOTHING_TO_DRAW"
    return _geometry(subject, "points", _value(_numbers(description)))


def _points(
    subject: FileSubject, description: CsvDescription | VectorDescription
) -> ChartDefinition | SkipReason:
    if description.kind == "csv":
        return _csv_points(subject, description)
    if not _only(description, "Point"):
        return "NOTHING_TO_DRAW"
    return _geometry(subject, "points", _value(description.numeric))


def _lines(
    subject: FileSubject, description: VectorDescription
) -> ChartDefinition | SkipReason:
    if not _only(description, "LineString"):
        return "NOTHING_TO_DRAW"
    return _geometry(
        subject, "lines", next(filter(_nameable, description.numeric), None)
    )


def _bars(
    subject: FileSubject, description: CsvDescription
) -> ChartDefinition | SkipReason:
    columns = description.columns
    value = next(iter(_numbers(description)), None)
    # The table source names the plotted column "value", so x cannot be called that.
    others = [
        c for c in columns if c.name not in (value, "value") and _nameable(c.name)
    ]
    if value is None or not others or not description.rows:
        return "NOTHING_TO_DRAW"
    x = next((c for c in others if c.dtype == "str"), others[0])
    query: dict[str, Any] = {"x": x.name, "value": value}
    if description.rows > MAX_BARS:
        query["head"] = MAX_BARS
    return _chart(subject, "table", query, "bar")


def _default(
    suffixes: frozenset[str],
    draw: Callable[[FileSubject, Any], ChartDefinition | SkipReason],
) -> Callable[[FileSubject], ChartDefinition | SkipReason]:
    """`draw` over the description of a file with one of `suffixes`."""

    def build(subject: FileSubject) -> ChartDefinition | SkipReason:
        suffix = _suffix(subject.path)
        if suffix not in _READABLE:
            return "NO_READER"
        if suffix not in suffixes:
            return "NOTHING_TO_DRAW"
        if suffix in CSV | VECTOR and (subject.size or 0) > MAX_TABLE_BYTES:
            return "TOO_LARGE"
        try:
            description = subject.describe()
        except UnprocessableError:
            return "UNREADABLE"
        return draw(subject, description)

    return build


FILE: tuple[Recipe, ...] = (
    Recipe(
        "file-grid",
        "Grid",
        "The first gridded variable on a map, averaged over time.",
        "file",
        _default(NETCDF, _grid),
    ),
    Recipe(
        "file-raster",
        "Raster",
        "The first band of the raster on a map.",
        "file",
        _default(RASTER, _raster),
    ),
    Recipe(
        "file-polygons",
        "Polygons by area",
        "The polygons on a map, coloured by their area.",
        "file",
        _default(VECTOR, _polygons),
    ),
    Recipe(
        "file-points",
        "Points",
        "The points on a map, coloured by their first number.",
        "file",
        _default(VECTOR | CSV, _points),
    ),
    Recipe(
        "file-lines",
        "Lines",
        "The lines on a map, coloured by their first number.",
        "file",
        _default(VECTOR, _lines),
    ),
    Recipe(
        "file-bars",
        "Bars",
        "The first numeric column of the table as bars.",
        "file",
        _default(CSV, _bars),
    ),
)


def _fits(slot: BoardSlot, values: dict[str, str]) -> bool:
    return slot.values.items() <= values.items()


def _card_row(
    subject: FileSubject,
) -> tuple[InputFile, BoardSlot | None, dict[str, str]] | None:
    """Return the card row drawing the file, its fitting slot and the values.

    A slot naming captured values wins over one naming none. Without a fitting slot
    a single matching row draws the file, while several leave it to its kind.
    """
    matching = [
        (row, values)
        for row in subject.knowledge.input_files()
        if (values := path_values(row.path, subject.path)) is not None
    ]
    fitting = [
        (row, slot, values)
        for row, values in matching
        for slot in row.board
        if _fits(slot, values)
    ]
    if fitting:
        return next((f for f in fitting if f[1].values), fitting[0])
    if len(matching) != 1:
        return None
    [(row, values)] = matching
    return row, None, values


def _card_entry(subject: FileSubject) -> CatalogueEntry | None:
    """Return the knowledge tree's figure of the file, if it can be drawn."""
    found = _card_row(subject)
    if found is None:
        return None
    row, slot, values = found
    built = build_definition(
        Folders(subject.list_files), row, Resolved(values, subject.path, present=True)
    )
    if isinstance(built, str):
        return None
    if slot is None:
        slug, title = "card-figure", PurePosixPath(subject.path).stem
        shows = row.shows
    else:
        slug, title = slot.slug, fill(slot.title, values)
        shows = slot.shows or row.shows
    return CatalogueEntry(
        slug=slug, title=title, role=fill(shows, values), definition=built
    )


def _once(describe: Callable[[], FileDescription]) -> Callable[[], FileDescription]:
    """`describe` run at most once, its refusal remembered too."""
    found: list[FileDescription | UnprocessableError] = []

    def call() -> FileDescription:
        if not found:
            try:
                found.append(describe())
            except UnprocessableError as exc:
                found.append(exc)
        if isinstance(found[0], UnprocessableError):
            raise found[0]
        return found[0]

    return call


def file_title(slug: str, definition: ChartDefinition, fallback: str) -> str:
    """Head the bars with the column they plot, which nothing drawn names."""
    if slug != "file-bars" or definition.source != "table":
        return fallback
    return definition.query.title or definition.query.value or fallback


def file_outcomes(subject: FileSubject) -> list[CatalogueEntry]:
    """Return the file's one figure, drawn or skipped."""
    if entry := _card_entry(subject):
        return [entry]
    subject = replace(subject, describe=_once(subject.describe))
    skips: list[tuple[Recipe, SkipReason]] = []
    for r in FILE:
        built = r.build(subject)
        if not isinstance(built, str):
            title = file_title(r.slug, built, r.title)
            return [
                CatalogueEntry(slug=r.slug, title=title, role=r.role, definition=built)
            ]
        skips.append((r, built))
    r, reason = next((s for s in skips if s[1] != "NOTHING_TO_DRAW"), skips[0])
    return [CatalogueEntry(slug=r.slug, title=r.title, role=r.role, skipped=reason)]
