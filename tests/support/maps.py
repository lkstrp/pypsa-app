"""Map layer builders shared by the map tests."""

from __future__ import annotations

from typing import Any, Literal

from pypsa_app.backend.schemas.maps import MapLayer, MapSource

GRID_PARAMS: dict[str, Any] = {"form": "cells", "query": {"variable": "t2m"}}


def map_layer(
    type_: str = "grid",
    *,
    kind: Literal["file", "network"] = "file",
    path: str = "data/era5.nc",
    params: dict[str, Any] | None = None,
    id_: str = "l1",
    name: str | None = None,
    hash_: str | None = None,
    visible: bool = True,
    opacity: float | None = None,
) -> MapLayer:
    """A typed layer, a grid layer on a project file by default."""
    return MapLayer(
        id=id_,
        type=type_,
        name=name,
        source=MapSource(kind=kind, path=path, hash=hash_),
        params=GRID_PARAMS if params is None else params,
        visible=visible,
        opacity=opacity,
    )


def map_layer_json(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """The layer as a route body."""
    return map_layer(*args, **kwargs).model_dump(mode="json")
