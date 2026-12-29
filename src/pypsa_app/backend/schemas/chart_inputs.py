"""Schemas of the file-bound chart sources.

The queries over a run's input files and the grid and geometry payloads they draw.
"""

from pathlib import PurePosixPath
from typing import Annotated, Any, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)

from pypsa_app.backend.schemas.limits import (
    LIST_MAX,
    PATH_MAX,
    Name,
    Note,
)

__all__ = [
    "Bbox",
    "CoordRange",
    "CsvColumn",
    "CsvDescription",
    "FileDescription",
    "FileWindow",
    "GeometryData",
    "GeometryKind",
    "GeometryQuery",
    "GridData",
    "GridQuery",
    "InputChrome",
    "Join",
    "NetcdfDescription",
    "NetcdfVariable",
    "ProjectPath",
    "RasterDescription",
    "RasterValue",
    "Reduction",
    "TableQuery",
    "VectorDescription",
    "Window",
    "normalized_path",
    "refuse_duplicate_files",
]

Bbox = tuple[float, float, float, float]  # west, south, east, north
GeometryKind = Literal["polygon", "point", "line"]
# An int is a position, any other str a label, and the literals name the reductions.
Reduction = Literal["mean", "sum", "first"] | int | Name
Aggregate = Literal["sum", "mean", "first"]
_VALUES_MAX = 500
_CODES_MAX = 256
Filters = Annotated[
    dict[
        Name,
        Name | float | Annotated[list[Name | float], Field(max_length=_VALUES_MAX)],
    ],
    Field(max_length=LIST_MAX),
]
Bands = (
    Annotated[int, Field(ge=2, le=12)]
    | Annotated[list[float], Field(min_length=2, max_length=13)]
)


def normalized_path(path: str) -> str:
    """`path` in its one posix spelling, the key files are compared by."""
    return PurePosixPath(path).as_posix()


def _project_relative(path: str) -> str:
    posix = PurePosixPath(path)
    if posix.is_absolute() or ".." in posix.parts:
        msg = f"file {path!r} must be project-relative, without '..'"
        raise ValueError(msg)
    return path


ProjectPath = Annotated[
    str,
    Field(min_length=1, max_length=PATH_MAX),
    AfterValidator(_project_relative),
]


def refuse_duplicate_files(files: list[str]) -> list[str]:
    """Return the `files` of a chart, refused when two name one file."""
    normalized = [normalized_path(p) for p in files]
    if len(set(normalized)) != len(normalized):
        msg = "duplicate file in the chart's files"
        raise ValueError(msg)
    return files


class FileWindow(BaseModel):
    """A project-relative geometry file framing the figure.

    Optionally the features whose `property` is in `values`.
    """

    model_config = ConfigDict(extra="forbid")

    file: ProjectPath = Field(description="A project-relative geometry file.")
    property: Name | None = Field(
        default=None, description="The feature property `values` filters on."
    )
    values: list[Name] | None = Field(
        default=None,
        max_length=_VALUES_MAX,
        description="Keep the features whose property is one of these.",
    )

    @model_validator(mode="after")
    def _both_or_neither(self) -> Self:
        if (self.property is None) != (self.values is None):
            msg = "window needs both `property` and `values`, or neither"
            raise ValueError(msg)
        return self


Window = Bbox | FileWindow


class Join(BaseModel):
    """A table joined onto the geometry's features by a property."""

    model_config = ConfigDict(extra="forbid")

    file: str = Field(
        min_length=1, max_length=PATH_MAX, description="The second file of the chart."
    )
    on: Name = Field(description="The feature property to join on.")
    value: Name = Field(description="The column that becomes the bound value.")
    key: Name | None = Field(
        default=None, description="The table column matched to `on`; defaults to `on`."
    )
    filters: Filters = Field(
        default_factory=dict, description="Keep the rows whose column equals a value."
    )
    aggregate: Aggregate = Field(
        default="sum", description="How rows sharing a key combine."
    )


class InputChrome(BaseModel):
    """The labels every file-bound query may override."""

    model_config = ConfigDict(extra="forbid")

    title: Name | None = Field(default=None, description="Replaces the default title.")
    unit: Name | None = Field(default=None, description="Replaces the file's unit.")
    credit: Note | None = Field(default=None, description="The data's attribution.")


class GridClass(BaseModel):
    """One class of a classed raster: the pixel codes it groups, and its colour."""

    model_config = ConfigDict(extra="forbid")

    label: Name = Field(
        min_length=1, description="The class name in legend and tooltip."
    )
    codes: list[int] = Field(
        min_length=1,
        max_length=_CODES_MAX,
        description="The pixel codes in this class.",
    )
    color: str | None = Field(
        default=None,
        pattern=r"^#[0-9a-fA-F]{6}$",
        description="A #rrggbb colour. Defaults to the categorical palette.",
    )


class GridQuery(InputChrome):
    """A gridded variable of a NetCDF file, drawn as cells."""

    variable: Name | None = Field(
        default=None,
        min_length=1,
        description="The variable to draw. Defaults to the only one with x and y.",
    )
    x: Name | None = Field(
        default=None,
        min_length=1,
        description="The dimension on x. Defaults to x, lon or longitude.",
    )
    y: Name | None = Field(
        default=None,
        min_length=1,
        description="The dimension on y. Defaults to y, lat or latitude.",
    )
    reduce: dict[Name, Reduction] = Field(
        default_factory=dict,
        max_length=LIST_MAX,
        description="Per remaining dimension: mean, sum, first, a position or a label.",
    )
    band: int | None = Field(
        default=None,
        ge=1,
        exclude_if=lambda v: v is None,
        description="The GeoTIFF band to draw. Defaults to 1; NetCDF takes none.",
    )
    classes: list[GridClass] | None = Field(
        default=None,
        max_length=32,
        exclude_if=lambda v: v is None,
        description="Group an integer GeoTIFF's codes into labelled classes, "
        "drawn as categories. Unlisted codes are blank.",
    )
    window: Window | None = Field(
        default=None, description="A bbox [west, south, east, north] or a file."
    )
    bands: Bands | None = Field(
        default=None, description="A band count (2-12) or 2 to 13 explicit edges."
    )
    range: tuple[float, float] | None = Field(
        default=None, description="Pin the colour scale to [min, max]."
    )

    @model_validator(mode="after")
    def _classes_are_unambiguous(self) -> Self:
        if self.classes is None:
            return self
        if self.bands is not None or self.range is not None:
            msg = "`classes` cannot be combined with `bands` or `range`"
            raise ValueError(msg)
        seen: set[int] = set()
        for cls in self.classes:
            for code in cls.codes:
                if code in seen:
                    msg = f"code {code} is listed in more than one class"
                    raise ValueError(msg)
                seen.add(code)
        return self


class GeometryQuery(InputChrome):
    """Features of a vector file, drawn as polygons, points or lines."""

    value: Name | None = Field(default=None, description="The property to colour by.")
    measure: Literal["area"] | None = Field(
        default=None,
        exclude_if=lambda v: v is None,
        description="Colour polygons by their area in km² instead of a property.",
    )
    category: Name | None = Field(
        default=None, description="The property that splits points into series."
    )
    filters: Filters = Field(
        default_factory=dict, description="Keep the features whose property matches."
    )
    lon: Name | None = Field(default=None, description="The CSV longitude column.")
    lat: Name | None = Field(default=None, description="The CSV latitude column.")
    wkt: Name | None = Field(default=None, description="The CSV WKT geometry column.")
    join: Join | None = Field(default=None, description="A table joined on.")
    window: Window | None = Field(
        default=None, description="A bbox [west, south, east, north] or a file."
    )
    bands: Bands | None = Field(
        default=None, description="A band count (2-12) or 2 to 13 explicit edges."
    )
    range: tuple[float, float] | None = Field(
        default=None, description="Pin the colour scale to [min, max]."
    )


class TableQuery(InputChrome):
    """A table of a CSV or NetCDF file."""

    variable: Name | None = Field(
        default=None,
        min_length=1,
        description="The NetCDF variable; optional when the file has only one.",
    )
    reduce: dict[Name, Reduction] = Field(
        default_factory=dict,
        max_length=LIST_MAX,
        description="Per remaining NetCDF dimension: mean, sum, first, a position "
        "or a label.",
    )
    x: Name = Field(min_length=1, description="The column on x.")
    series: Name | None = Field(
        default=None, description="The column splitting series."
    )
    value: Name | None = Field(default=None, description="The column to plot.")
    filters: Filters = Field(
        default_factory=dict, description="Keep the rows whose column equals a value."
    )
    aggregate: Aggregate = Field(
        default="sum", description="How rows sharing x and series combine."
    )
    scale: float | None = Field(
        default=None,
        exclude_if=lambda v: v is None,
        description="Multiply every value, e.g. 0.001 to draw EUR/MW as EUR/kW.",
    )
    head: int | None = Field(
        default=None,
        ge=1,
        exclude_if=lambda v: v is None,
        description="Keep the first n rows left after filters.",
    )


type AreaRole = Literal["water", "forest", "builtUp"]
type LineRole = Literal[
    "river", "trunk", "motorway", "rail", "coast", "stateBorder", "countryBorder"
]


class MapPlace(BaseModel):
    """A town a map labels, with the weight its label carries."""

    name: str
    lon: float
    lat: float
    tier: int = Field(
        ge=0, le=3, description="0 a capital, 1 a major city, 2 a city, 3 a town."
    )


class MapContext(BaseModel):
    """What a map stands on, read from OpenStreetMap vector tiles for `bbox`.

    Water and land cover, rivers, roads, rail, the coast, borders and towns.
    """

    bbox: Bbox
    zoom: int = Field(description="The tile zoom it was read at; sets line weights.")
    areas: dict[AreaRole, dict[str, Any]] = Field(
        description="One GeoJSON geometry per role, in lon/lat."
    )
    lines: dict[LineRole, list[list[list[float]]]] = Field(
        description="Polylines of lon/lat pairs per role."
    )
    places: list[MapPlace]
    credit: str = Field(description="Whom the map credits; the licences ask it.")


class GridCategory(BaseModel):
    """A class of a classed grid: its label and colour, null for the palette."""

    label: str
    color: str | None


class GridData(BaseModel):
    """Cell values on a regular grid, rows y ascending.

    `values[j][i]` is the cell at `y[j]`, `x[i]`.
    """

    kind: Literal["grid"] = "grid"
    x: list[float]
    y: list[float]
    values: list[list[float | None]]
    name: str
    factor: int
    bbox: Bbox
    context: list[dict[str, Any]] | None = None
    categories: list[GridCategory] | None = Field(
        default=None,
        exclude_if=lambda v: v is None,
        description="The classes in index order; `values` are then class indices.",
    )


class GeometryData(BaseModel):
    """GeoJSON features in lon/lat with their properties."""

    kind: Literal["geometry"] = "geometry"
    geometry: GeometryKind
    features: list[dict[str, Any]]
    value: str | None = None
    category: str | None = None
    name: str
    key: str
    simplified: float | None = None
    bbox: Bbox
    context: list[dict[str, Any]] | None = None
    numeric: list[str] = Field(
        default_factory=list,
        description="The file's numeric properties, joined value included, in file "
        "order; `features` carry only the drawn ones.",
    )


class NetcdfVariable(BaseModel):
    """One data variable of a NetCDF file."""

    name: str
    dims: list[str]
    shape: list[int]
    dtype: str
    long_name: str | None = None
    units: str | None = None


class CoordRange(BaseModel):
    """A coordinate's size and its extent."""

    size: int
    min: float | str | None = None
    max: float | str | None = None


class NetcdfDescription(BaseModel):
    """What a NetCDF file holds: its variables, coordinates and attributes."""

    kind: Literal["netcdf"] = "netcdf"
    variables: list[NetcdfVariable]
    coords: dict[str, CoordRange]
    attrs: dict[str, str]


class VectorDescription(BaseModel):
    """What a vector file holds: its geometry types, properties and extent."""

    kind: Literal["geojson"] = "geojson"
    geometry_types: list[str]
    features: int
    properties: list[str]
    numeric: list[str]
    bbox: Bbox | None
    crs: str


class RasterValue(BaseModel):
    """A distinct raster value and the number of pixels holding it."""

    value: float
    count: int


class RasterDescription(BaseModel):
    """What a GeoTIFF holds: its grid, extent and, for integers, its values."""

    kind: Literal["raster"] = "raster"
    bands: int
    dtype: str
    crs: str
    width: int
    height: int
    pixel_size: tuple[float, float]  # x, y in CRS units
    bounds: Bbox  # in the file's CRS
    bbox: Bbox  # lon/lat
    nodata: float | None
    block_bytes: int  # one block decoded, the least any read holds
    # Most frequent first; null for a float raster or a block too large to read.
    values: list[RasterValue] | None
    values_truncated: bool


class CsvColumn(BaseModel):
    """A CSV column, its dtype and, for finite numbers, their extent."""

    name: str
    dtype: str
    min: float | None = None
    max: float | None = None


class CsvDescription(BaseModel):
    """What a CSV file holds: its columns, row count and first rows."""

    kind: Literal["csv"] = "csv"
    columns: list[CsvColumn]
    rows: int
    sample: list[dict[str, Any]]


FileDescription = Annotated[
    NetcdfDescription | RasterDescription | VectorDescription | CsvDescription,
    Field(discriminator="kind"),
]
