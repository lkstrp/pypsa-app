"""A map layer's conversion to a chart definition and the refusals around it."""

from typing import Any

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.maps import MapLayer, MapSource, MapSpec
from pypsa_app.backend.services.maps.layers import definition_of, validate_spec


def layer(
    type_: str = "grid",
    *,
    kind: str = "file",
    path: str = "data/era5.nc",
    params: dict[str, Any] | None = None,
    id_: str = "l1",
) -> MapLayer:
    return MapLayer(
        id=id_,
        type=type_,
        name=None,
        source=MapSource(kind=kind, path=path, hash=None),  # type: ignore[arg-type]
        params={"form": "cells", "query": {"variable": "t2m"}}
        if params is None
        else params,
        visible=True,
        opacity=None,
    )


def test_grid_becomes_a_file_chart() -> None:
    definition = definition_of(layer())

    assert definition.source == "grid"
    assert definition.files == ["data/era5.nc"]


def test_grid_accepts_a_colormap_style() -> None:
    params = {
        "form": "cells",
        "query": {"variable": "t2m"},
        "style": {"colormap": "magma"},
    }

    assert definition_of(layer(params=params)).style.colormap == "magma"  # type: ignore[union-attr]


def test_grid_refuses_an_unknown_colormap() -> None:
    params = {"form": "cells", "query": {}, "style": {"colormap": "jet"}}

    with pytest.raises(UnprocessableError, match="colormap"):
        definition_of(layer(params=params))


def test_geometry_refuses_a_colormap_style() -> None:
    params = {"form": "choropleth", "query": {}, "style": {"colormap": "magma"}}

    with pytest.raises(UnprocessableError, match="colormap"):
        definition_of(layer("geometry", path="regions.geojson", params=params))


def test_geometry_join_file_becomes_a_second_path() -> None:
    definition = definition_of(
        layer(
            "geometry",
            path="regions.geojson",
            params={
                "form": "choropleth",
                "query": {"join": {"file": "values.csv", "on": "id", "value": "v"}},
            },
        )
    )

    assert definition.files == ["regions.geojson", "values.csv"]


def test_geometry_keeps_an_automatic_form() -> None:
    params = {"form": "automatic", "query": {"category": "kind"}}

    definition = definition_of(layer("geometry", path="sites.geojson", params=params))

    assert definition.form == "automatic"


def test_capacity_map_becomes_a_network_chart() -> None:
    definition = definition_of(
        layer(
            "capacity_map",
            kind="network",
            path="results/n.nc",
            params={"form": "capacity_map", "query": {}},
        )
    )

    assert definition.networks == ["results/n.nc"]


@pytest.mark.parametrize(
    "bad",
    [
        layer("heatmap"),
        layer("grid", params={"query": {"nope": 1}}),
        layer("grid", params={}),
        layer("grid", params={"surprise": 1, "query": {}}),
        layer("grid", path="/etc/passwd"),
        layer("grid", path="../outside.nc"),
        layer("grid", kind="network"),
        layer("capacity_map", kind="file", params={"form": "capacity_map"}),
    ],
)
def test_a_bad_layer_is_unprocessable(bad: MapLayer) -> None:
    with pytest.raises(UnprocessableError):
        definition_of(bad)


def test_a_duplicate_layer_id_is_unprocessable() -> None:
    spec = MapSpec(version=1, camera=None, basemap=None, layers=[layer(), layer()])

    with pytest.raises(UnprocessableError, match="duplicate"):
        validate_spec(spec)


def _network(params: dict[str, Any]) -> MapLayer:
    return layer("network", kind="network", path="networks/base.nc", params=params)


def test_a_network_layer_validates_its_params_by_the_frontend_keys() -> None:
    params = {"carrier": "AC", "busColor": "s:market_price", "hiddenCarriers": ["gas"]}
    spec = MapSpec(version=1, layers=[_network(params), _network({})])  # type: ignore[call-arg]
    spec.layers[1].id = "l2"

    validate_spec(spec)


@pytest.mark.parametrize(
    "bad",
    [
        _network({"surprise": 1}),
        _network({"bus_color": "s:x"}),
        _network({"scale": "big"}),
        layer("network", kind="file", path="networks/base.nc", params={}),
    ],
)
def test_a_bad_network_layer_is_unprocessable(bad: MapLayer) -> None:
    spec = MapSpec(version=1, layers=[bad])  # type: ignore[call-arg]

    with pytest.raises(UnprocessableError):
        validate_spec(spec)


def test_a_network_layer_is_never_rendered_as_a_chart() -> None:
    with pytest.raises(UnprocessableError, match="browser"):
        definition_of(_network({}))


def test_a_spec_keeps_its_clock() -> None:
    spec = MapSpec.model_validate({"version": 1, "clock": "D:2020-01-02T00:00:00.000Z"})

    assert spec.clock == "D:2020-01-02T00:00:00.000Z"
