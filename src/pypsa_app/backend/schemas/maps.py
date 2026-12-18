"""Map document schemas: a named, stored layer stack, its camera and clock."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, RootModel, field_validator

from pypsa_app.backend.schemas.charts import ChartRenderResponse
from pypsa_app.backend.schemas.common import name_not_blank


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MapCamera(_Strict):
    # MapLibre reports unwrapped longitudes past the antimeridian, so the
    # longitude is finite but unbounded.
    center: tuple[
        Annotated[float, Field(allow_inf_nan=False)],
        Annotated[float, Field(ge=-90, le=90, allow_inf_nan=False)],
    ]
    zoom: float = Field(ge=0, le=24, allow_inf_nan=False)


class MapSource(_Strict):
    kind: Literal["file", "network"]
    # Project-relative, as chart definitions are.
    path: str = Field(min_length=1)
    # The source hash the layer last rendered against.
    hash: str | None = None


class MapLayer(_Strict):
    id: str = Field(min_length=1, pattern=r"^[^/]+$")
    type: str
    name: str | None = None
    source: MapSource
    # Chart params: a subset of form, query, style and echarts.
    params: dict[str, Any]
    visible: bool = True
    opacity: float | None = Field(default=None, ge=0, le=1)


class MapSpec(_Strict):
    version: Literal[1]
    camera: MapCamera | None = None
    # In the tab's `t` format, and a tab's own `t` overrides it.
    clock: str | None = Field(default=None, max_length=64)
    basemap: str | None = None
    layers: list[MapLayer] = Field(default_factory=list)


class MapCreate(_Strict):
    project_id: UUID
    name: str = Field(default="Untitled map", min_length=1, max_length=255)
    spec: MapSpec | None = None

    _name_not_blank = field_validator("name")(name_not_blank)


class MapUpdate(_Strict):
    """A whole-document save, carrying the updated_at it was based on."""

    updated_at: datetime
    name: str | None = Field(default=None, min_length=1, max_length=255)
    spec: MapSpec | None = None

    _name_not_blank = field_validator("name")(name_not_blank)


class MapListItem(BaseModel):
    id: UUID
    project_id: UUID
    name: str
    layer_count: int
    updated_at: datetime


class MapResponse(BaseModel):
    id: UUID
    project_id: UUID
    name: str
    spec: MapSpec
    created_at: datetime
    updated_at: datetime


class MapLayerRenderBody(_Strict):
    """A layer to draw and the project whose files and networks it reads."""

    project_id: UUID
    layer: MapLayer


class MapLayerReady(BaseModel):
    state: Literal["ready"] = "ready"
    # The combined content hash of every path the layer reads.
    hash: str
    chart: ChartRenderResponse


class MapLayerMissing(BaseModel):
    state: Literal["missing"] = "missing"
    path: str


class MapLayerRender(
    RootModel[Annotated[MapLayerReady | MapLayerMissing, Field(discriminator="state")]]
):
    """What a layer render answers: the chart with its source hash.

    Or the path of a source that is gone.
    """


class MapSourceNetwork(BaseModel):
    path: str
    name: str


class MapSourceFile(BaseModel):
    path: str
    name: str


class MapSourceRunFile(MapSourceFile):
    run_id: UUID


class MapSources(BaseModel):
    networks: list[MapSourceNetwork]
    run_files: list[MapSourceRunFile]
    project_files: list[MapSourceFile]
