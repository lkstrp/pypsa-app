"""`RecordReader.bus_locations`, the one bus placement read."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any, cast

import pandas as pd
import pytest

from recordstats.buses import bus_locations
from recordstats.cache import open_record
from tests.recordstats.fixtures import group_of
from tests.recordstats.networks import timed_network, write_record_dir

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    import pypsa

    from recordstats.reader import RecordReader
    from tests.recordstats.fixtures import FixtureStore

pytestmark = group_of("ac_dc_meshed")


COLUMNS = ["name", "carrier", "location", "x", "y"]


@pytest.fixture
def locations_of(tmp_path: Path) -> Iterator[Any]:
    """A factory reading `bus_locations` off a network's record."""
    opened: list[RecordReader] = []

    def read(n: pypsa.Network) -> pd.DataFrame:
        path = tmp_path / f"record-{len(opened)}"
        write_record_dir(n, path)
        reader = open_record(path)
        opened.append(reader)
        return reader.bus_locations()

    yield read
    for reader in opened:
        reader.close()


def _network(*buses: dict[str, Any]) -> pypsa.Network:
    n = timed_network()
    n.add("Carrier", ["AC", "H2"])
    for bus in buses:
        n.add("Bus", **bus)
    return n


def test_meshed_example_places_every_bus(stats_fixtures: FixtureStore) -> None:
    member = stats_fixtures.get("ac_dc_meshed").members[0]
    frame = stats_fixtures.reader(member).bus_locations()

    assert list(frame.columns) == COLUMNS
    assert frame["x"].notna().all()
    assert frame["y"].notna().all()
    assert (frame["location"] == frame["name"]).all()
    expected = member.network.buses.carrier.sort_index()
    assert frame["carrier"].tolist() == expected.tolist()


def test_a_bus_takes_its_locations_coordinates_else_its_own(locations_of: Any) -> None:
    placed = {
        # name: its fields, then the location and coordinates it reads
        "Z": ({"x": 0.0, "y": 0.0}, ("Z", 0.0, 0.0)),
        "corner": ({"x": 180.0, "y": -90.0}, ("corner", 180.0, -90.0)),
        "A": ({"carrier": "AC", "x": 10.0, "y": 50.0, "location": ""}, ("A", 10, 50)),
        "H": ({"carrier": "H2", "x": 1.0, "y": 2.0, "location": "A"}, ("A", 10, 50)),
        "far": ({"x": 180.5, "y": 50.0}, ("far", math.nan, math.nan)),
        "south": ({"x": 0.0, "y": -90.5}, ("south", math.nan, math.nan)),
        "near": ({"x": 3.0, "y": 4.0, "location": "far"}, ("far", 3.0, 4.0)),
    }

    frame = locations_of(
        _network(*({"name": name, **fields} for name, (fields, _) in placed.items()))
    )

    assert list(frame.columns) == COLUMNS
    assert list(frame["name"]) == sorted(placed)
    want = pd.DataFrame([placed[name][1] for name in frame["name"]])
    want.columns = ["location", "x", "y"]
    pd.testing.assert_frame_equal(
        frame[["location", "x", "y"]], want, check_dtype=False
    )


def test_record_without_buses_is_the_empty_frame(locations_of: Any) -> None:
    frame = locations_of(timed_network())

    assert list(frame.columns) == COLUMNS
    assert frame.empty


def test_missing_carrier_column_reads_none() -> None:
    class Stub:
        components = ("Bus",)

        def static(self, component: str) -> pd.DataFrame:
            return pd.DataFrame({"name": ["A"], "x": [1.0], "y": [2.0]})

    frame = bus_locations(cast("RecordReader", Stub()))

    assert frame["carrier"].tolist() == [None]
    assert frame["x"].tolist() == [1.0]


def test_missing_coordinate_column_places_nothing() -> None:
    class Stub:
        components = ("Bus",)

        def static(self, component: str) -> pd.DataFrame:
            return pd.DataFrame({"name": ["A"], "carrier": ["AC"], "x": [1.0]})

    frame = bus_locations(cast("RecordReader", Stub()))

    assert frame["x"].isna().all()
    assert frame["y"].isna().all()
