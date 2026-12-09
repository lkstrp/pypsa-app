"""Layer validation: each layer becomes a chart definition, the Python mirror of
the frontend ``definitionOf`` in ``features/map/layers/chart-query.ts``.

Phase-2 layer types carry chart params, so the chart schema is the validator.
A new layer type adds an entry to ``LAYER_TYPES``.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Literal

from pydantic import TypeAdapter, ValidationError

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import ChartDefinition

if TYPE_CHECKING:
    from collections.abc import Callable

    from pypsa_app.backend.schemas.maps import MapLayer, MapSpec

PARAM_KEYS = frozenset({"form", "query", "style", "echarts"})

_DEFINITION: TypeAdapter[ChartDefinition] = TypeAdapter(ChartDefinition)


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


def definition_of(layer: MapLayer) -> ChartDefinition:
    """The chart definition ``layer`` renders; `UnprocessableError` when invalid."""
    spec = LAYER_TYPES.get(layer.type)
    if spec is None:
        raise _refuse(layer, f"unknown layer type {layer.type!r}")
    if layer.source.kind != spec.source_kind:
        raise _refuse(
            layer,
            f"a {layer.type} layer reads a {spec.source_kind}, "
            f"not a {layer.source.kind}",
        )
    path = PurePosixPath(layer.source.path)
    if path.is_absolute() or ".." in path.parts:
        raise _refuse(
            layer, f"path {layer.source.path!r} must be project-relative, without '..'"
        )
    extra = sorted(set(layer.params) - PARAM_KEYS)
    if extra:
        raise _refuse(layer, f"unknown params {extra}, allowed: {sorted(PARAM_KEYS)}")
    raw = {**layer.params, **spec.to_definition(layer.source.path, layer.params)}
    try:
        return _DEFINITION.validate_python(raw)
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()
        )
        raise _refuse(layer, f"bad params ({details})") from exc


def validate_spec(spec: MapSpec) -> None:
    """Raise `UnprocessableError` for a duplicate layer id or an invalid layer."""
    seen: set[str] = set()
    for layer in spec.layers:
        if layer.id in seen:
            raise _refuse(layer, "duplicate layer id")
        seen.add(layer.id)
        definition_of(layer)
