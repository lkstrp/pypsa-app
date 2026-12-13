"""Map schemas: the camera bounds and the layer id."""

import pytest
from pydantic import ValidationError

from pypsa_app.backend.schemas.maps import MapCamera, MapLayer


@pytest.mark.parametrize("lat", [91, -91])
def test_a_latitude_beyond_90_is_refused(lat: float) -> None:
    with pytest.raises(ValidationError):
        MapCamera(center=(0, lat), zoom=1)


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_a_non_finite_camera_is_refused(bad: float) -> None:
    for center, zoom in [((bad, 0), 1), ((0, bad), 1), ((0, 0), bad)]:
        with pytest.raises(ValidationError):
            MapCamera(center=center, zoom=zoom)


def test_a_valid_camera_is_accepted() -> None:
    camera = MapCamera(center=(0, 45), zoom=4)
    assert camera.center == (0, 45)


def test_an_unwrapped_longitude_is_accepted() -> None:
    assert MapCamera(center=(190, 0), zoom=1).center == (190, 0)


@pytest.mark.parametrize("zoom", [25, -1])
def test_a_zoom_outside_0_to_24_is_refused(zoom: float) -> None:
    with pytest.raises(ValidationError):
        MapCamera(center=(0, 0), zoom=zoom)


def test_layer_id_with_slash_is_refused() -> None:
    with pytest.raises(ValidationError):
        MapLayer(
            id="a/b", type="grid", source={"kind": "file", "path": "x.tif"}, params={}
        )
