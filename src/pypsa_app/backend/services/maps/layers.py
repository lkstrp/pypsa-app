"""Layer validation: each chart layer becomes a chart definition.

It is the Python mirror of the frontend ``definitionOf`` in
``features/map/layers/chart-query.ts``.

Chart layer types carry chart params, so the chart schema is the validator. A
``network`` layer is drawn in the browser and never rendered here; its params
are checked against `NetworkLayerParams`. A new chart layer type adds an entry
to ``LAYER_TYPES``.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import ChartDefinition

if TYPE_CHECKING:
    from collections.abc import Callable

    from pypsa_app.backend.schemas.maps import MapLayer, MapSpec

PARAM_KEYS = frozenset({"form", "query", "style", "echarts"})

_DEFINITION: TypeAdapter[ChartDefinition] = TypeAdapter(ChartDefinition)

NETWORK_TYPE = "network"


class NetworkLayerParams(BaseModel):
    """Mirror the frontend ``networkParams``, by its camelCase keys.

    See ``features/map/layers/network/params.ts``.
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    carrier: str = ""
    size: str = ""
    bus_color: str = Field(default="", alias="busColor")
    width: str = ""
    branch_color: str = Field(default="", alias="branchColor")
    bus_cmap: str = Field(default="", alias="busCmap")
    branch_cmap: str = Field(default="", alias="branchCmap")
    flow: bool = True
    pie: bool = True
    split: bool = False
    scale: float = 1
    hidden_layers: list[str] = Field(default_factory=list, alias="hiddenLayers")
    hidden_carriers: list[str] = Field(default_factory=list, alias="hiddenCarriers")
    geometry: bool = False


@dataclass(frozen=True)
class LayerTypeSpec:
    source_kind: Literal["file", "network"]
    # The chart definition's fields beyond the params: source and its paths.
    to_definition: Callable[[str, dict[str, Any]], dict[str, Any]]


def _files(path: str, _params: dict[str, Any]) -> dict[str, Any]:
    return {"source": "grid", "files": [path]}


def _geometry(path: str, params: dict[str, Any]) -> dict[str, Any]:
    query = params.get("query")
    join = query.get("join") if isinstance(query, dict) else None
    join_file = join.get("file") if isinstance(join, dict) else None
    files = [path] if join_file is None else [path, join_file]
    return {"source": "geometry", "files": files}


def _network(path: str, _params: dict[str, Any]) -> dict[str, Any]:
    return {"source": "capacity_map", "networks": [path]}


LAYER_TYPES: dict[str, LayerTypeSpec] = {
    "grid": LayerTypeSpec("file", _files),
    "geometry": LayerTypeSpec("file", _geometry),
    "capacity_map": LayerTypeSpec("network", _network),
}


def _refuse(layer: MapLayer, why: str) -> UnprocessableError:
    return UnprocessableError(f"Layer {layer.id!r}: {why}")


def _check_source(layer: MapLayer, kind: Literal["file", "network"]) -> None:
    if layer.source.kind != kind:
        raise _refuse(
            layer, f"a {layer.type} layer reads a {kind}, not a {layer.source.kind}"
        )
    path = PurePosixPath(layer.source.path)
    if path.is_absolute() or ".." in path.parts:
        raise _refuse(
            layer, f"path {layer.source.path!r} must be project-relative, without '..'"
        )


def _bad_params(layer: MapLayer, exc: ValidationError) -> UnprocessableError:
    details = "; ".join(
        f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()
    )
    return _refuse(layer, f"bad params ({details})")


def _check_network(layer: MapLayer) -> None:
    _check_source(layer, "network")
    try:
        NetworkLayerParams.model_validate(layer.params)
    except ValidationError as exc:
        raise _bad_params(layer, exc) from exc


def definition_of(layer: MapLayer) -> ChartDefinition:
    """Return the chart definition ``layer`` renders.

    `UnprocessableError` when invalid or when the layer is a network layer, which
    only the browser draws.
    """
    if layer.type == NETWORK_TYPE:
        raise _refuse(layer, "a network layer is drawn in the browser, not rendered")
    spec = LAYER_TYPES.get(layer.type)
    if spec is None:
        raise _refuse(layer, f"unknown layer type {layer.type!r}")
    _check_source(layer, spec.source_kind)
    extra = sorted(set(layer.params) - PARAM_KEYS)
    if extra:
        raise _refuse(layer, f"unknown params {extra}, allowed: {sorted(PARAM_KEYS)}")
    raw = {**layer.params, **spec.to_definition(layer.source.path, layer.params)}
    try:
        return _DEFINITION.validate_python(raw)
    except ValidationError as exc:
        raise _bad_params(layer, exc) from exc


def validate_spec(spec: MapSpec) -> None:
    """Raise `UnprocessableError` for a duplicate layer id or an invalid layer."""
    seen: set[str] = set()
    for layer in spec.layers:
        if layer.id in seen:
            raise _refuse(layer, "duplicate layer id")
        seen.add(layer.id)
        if layer.type == NETWORK_TYPE:
            _check_network(layer)
        else:
            definition_of(layer)
