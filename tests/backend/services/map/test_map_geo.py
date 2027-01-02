"""The map payload, one bus carrier's locations and branches, read off the record.

`network_map` runs on the record of a hand-built network, and a few tests go
through the route for its status and wiring.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pandas as pd
import pypsa
import pytest
from datarecord.tools.pypsa import PyPSA
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.project_networks import router as networks_router
from pypsa_app.backend.errors import ConflictError
from pypsa_app.backend.services.map import geo
from pypsa_app.backend.workdir.manifest import (
    record_version,
)
from recordstats import (
    clear_record_cache,
    open_record,
    record_cache_misses,
)
from tests.support.networks import (
    RecordedNetwork,
    two_period_network,
)
from tests.support.record_copies import recorded_copy, template

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import httpx
    from fastapi import APIRouter, FastAPI


# One worker writes the records.
pytestmark = pytest.mark.xdist_group("map_geo")


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((networks_router, "/projects"),)


def _sited_network() -> pypsa.Network:
    """AC buses a0..a2 with an H2 twin at each site, plus two drawing edge cases.

    `nowhere` (AC) has an out-of-range `x` (a NaN one is stored as the default
    0.0, so cannot stand for a missing coordinate). `far` (H2) has an
    out-of-range `x` and an empty `location`, so it folds onto itself rather
    than any AC site.
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", ["AC", "H2", "DC", "H2 pipeline", "wind", "solar", "battery"])
    for i in range(3):
        n.add("Bus", f"a{i}", carrier="AC", x=float(i), y=float(i), location=f"a{i}")
        n.add("Bus", f"h{i}", carrier="H2", location=f"a{i}")
    n.add("Bus", "nowhere", carrier="AC", x=500.0, y=0.0, location="nowhere")
    n.add("Bus", "far", carrier="H2", x=500.0, y=0.0, location="")

    n.add("Line", "line-a0-a1", bus0="a0", bus1="a1", s_nom=100.0)
    n.add("Line", "line-a1-a2", bus0="a1", bus1="a2", s_nom=200.0)
    n.add("Link", "dc-a0-a2", bus0="a0", bus1="a2", carrier="DC", p_nom=50.0)
    n.add(
        "Link",
        "h2-pipeline",
        bus0="h0",
        bus1="h1",
        carrier="H2 pipeline",
        p_nom=30.0,
        length=42.0,
    )
    n.add("Link", "electrolysis", bus0="a0", bus1="h0", p_nom=10.0)

    n.add("Generator", ["wind1", "wind2"], bus="a0", carrier="wind", p_nom=[10.0, 20.0])
    n.add("Generator", "solar1", bus="a0", carrier="solar", p_nom=5.0)
    n.add("Load", "load1", bus="a1")
    n.add("StorageUnit", "storage1", bus="a2", carrier="battery", p_nom=15.0)
    return n


@dataclass(frozen=True)
class MapClient:
    client: TestClient
    network: RecordedNetwork

    def get(self, **params: Any) -> httpx.Response:
        return self.network.get(self.client, "map", **params)

    def fetch(self, **params: Any) -> dict[str, Any]:
        res = self.get(**params)
        assert res.status_code == 200, res.text
        return res.json()


def _map(
    build: Callable[[], pypsa.Network], carrier: str | None = None
) -> dict[str, Any]:
    """The payload of `build`'s record, as the route sends it."""
    return geo.network_map(template(build)[1], carrier).model_dump(mode="json")


@pytest.fixture
def sited(app: FastAPI) -> MapClient:
    return MapClient(TestClient(app), recorded_copy(_sited_network))


def test_the_route_serves_the_payload_of_the_asked_carrier(sited: MapClient) -> None:
    record = sited.network.record_dir
    for carrier in ("AC", "H2"):
        body = sited.fetch(carrier=carrier)
        assert body == geo.network_map(record, carrier).model_dump(mode="json")
        assert body["carrier"] == carrier
        assert body["version"] == record_version(record)


def test_the_default_carrier_is_ac_with_both_carriers_listed() -> None:
    body = _map(_sited_network)

    assert body["carrier"] == "AC"
    assert body["carriers"] == ["AC", "H2"]


def test_the_ac_view_drops_the_uncoordinated_bus() -> None:
    body = _map(_sited_network, "AC")

    assert body["dropped"] == 1
    assert set(body["locations"]["name"]) == {"a0", "a1", "a2"}
    assert set(body["locations"]["bus"]) == {"a0", "a1", "a2"}
    assert len(body["edges"]["name"]) == 3
    assert "h2-pipeline" not in body["edges"]["name"]


def test_h2_buses_fold_onto_their_ac_sites_coordinates() -> None:
    ac = _map(_sited_network, "AC")
    h2 = _map(_sited_network, "H2")

    assert h2["dropped"] == 1  # "far"
    assert set(h2["locations"]["name"]) == {"a0", "a1", "a2"}
    assert set(h2["locations"]["bus"]) == {"h0", "h1", "h2"}

    ac_xy = dict(
        zip(ac["locations"]["name"], zip(ac["locations"]["x"], ac["locations"]["y"]))
    )
    h2_xy = dict(
        zip(h2["locations"]["name"], zip(h2["locations"]["x"], h2["locations"]["y"]))
    )
    assert h2_xy == ac_xy


def test_only_the_chosen_carriers_edges_appear() -> None:
    ac = _map(_sited_network, "AC")
    h2 = _map(_sited_network, "H2")

    assert set(ac["edges"]["name"]) == {"line-a0-a1", "line-a1-a2", "dc-a0-a2"}
    assert set(h2["edges"]["name"]) == {"h2-pipeline"}
    pipeline_idx = h2["edges"]["name"].index("h2-pipeline")
    assert h2["edges"]["length"][pipeline_idx] == 42.0


def test_the_electrolysis_link_is_a_conversion_not_an_edge_on_either_view() -> None:
    ac = _map(_sited_network, "AC")
    h2 = _map(_sited_network, "H2")

    assert "electrolysis" not in ac["edges"]["name"]
    assert "electrolysis" not in h2["edges"]["name"]

    for body in (ac, h2):
        conversions = body["conversions"]["a0"]
        names = [c["name"] for c in conversions]
        assert "electrolysis" in names
        conv = next(c for c in conversions if c["name"] == "electrolysis")
        assert conv["from_carrier"] == "AC"
        assert conv["to_carrier"] == "H2"


def test_units_are_grouped_by_location_component_and_carrier() -> None:
    body = _map(_sited_network, "AC")

    a0_units = {(u["component"], u["carrier"]): u for u in body["units"]["a0"]}
    wind = a0_units[("Generator", "wind")]
    assert wind["count"] == 2
    assert wind["capacity"] == 30.0
    assert ("Generator", "solar") in a0_units

    a1_units = {(u["component"], u["carrier"]): u for u in body["units"]["a1"]}
    load = a1_units[("Load", "")]
    assert load["count"] == 1
    assert load["capacity"] is None


def test_edges_and_conversions_carry_no_capacity() -> None:
    body = _map(_sited_network, "AC")

    assert "capacity" not in body["edges"]
    assert body["conversions"]["a0"]
    assert all("capacity" not in c for c in body["conversions"]["a0"])


def test_units_equal_the_engine() -> None:
    body = _map(_sited_network, "AC")

    units = {
        (loc, u["component"], u["carrier"]): (u["count"], u["capacity"])
        for loc, items in body["units"].items()
        for u in items
    }
    assert units == {
        ("a0", "Generator", "wind"): (2, 30.0),
        ("a0", "Generator", "solar"): (1, 5.0),
        ("a1", "Load", ""): (1, None),
        ("a2", "StorageUnit", "battery"): (1, 15.0),
    }
    assert not any(c == "Link" for _, c, _ in units)


def test_an_inactive_generator_counts_and_adds_no_capacity() -> None:
    def network() -> pypsa.Network:
        n = _sited_network()
        n.add("Generator", "off", bus="a0", carrier="wind", p_nom=100.0, active=False)
        return n

    body = _map(network, "AC")

    wind = next(u for u in body["units"]["a0"] if u["carrier"] == "wind")
    assert wind["count"] == 3
    assert wind["capacity"] == 30.0


def test_a_group_counts_and_sizes_over_the_same_buses() -> None:
    def network() -> pypsa.Network:
        n = pypsa.Network()
        n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
        n.add("Carrier", ["AC", "wind"])
        n.add("Bus", "p", carrier="AC", x=0.0, y=0.0, location="p")
        n.add("Bus", "q", carrier="AC", x=500.0, y=0.0, location="p")
        n.add("Generator", "wind-p", bus="p", carrier="wind", p_nom=10.0)
        n.add("Generator", "wind-q", bus="q", carrier="wind", p_nom=20.0)
        return n

    body = _map(network, "AC")

    (wind,) = body["units"]["p"]
    assert (wind["count"], wind["capacity"]) == (1, 10.0)


def test_a_location_naming_an_out_of_range_bus_leaves_the_referrer_in_place() -> None:
    def network() -> pypsa.Network:
        n = pypsa.Network()
        n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
        n.add("Carrier", ["AC", "H2"])
        n.add("Bus", "bad", carrier="AC", x=500.0, y=0.0, location="bad")
        n.add("Bus", "h", carrier="H2", x=3.0, y=4.0, location="bad")
        return n

    body = _map(network, "H2")

    assert body["dropped"] == 0
    assert body["locations"]["name"] == ["bad"]
    assert body["locations"]["bus"] == ["h"]
    assert (body["locations"]["x"], body["locations"]["y"]) == ([3.0], [4.0])


def test_an_unknown_carrier_is_a_404(sited: MapClient) -> None:
    res = sited.get(carrier="Nonesuch")

    assert res.status_code == 404, res.text
    assert res.json()["detail"] == "Carrier 'Nonesuch' has no buses"


def _versions(*versions: str) -> Callable[[Path], str]:
    """A version reader that sees the record at `versions`, one per version check."""
    seen = iter(versions)
    return lambda _path: next(seen)


def test_a_record_replaced_mid_read_is_read_again_at_its_new_version() -> None:
    payload = geo.network_map(
        template(_sited_network)[1],
        None,
        version_of=_versions("old", "new", "new", "new"),
    )

    assert payload.version == "new"


def test_a_record_replaced_under_every_read_is_a_conflict() -> None:
    with pytest.raises(ConflictError):
        geo.network_map(
            template(_sited_network)[1],
            None,
            version_of=_versions("v1", "v2", "v3", "v4"),
        )


def test_a_map_request_opens_the_record_once_and_the_next_hits_the_cache(
    sited: MapClient,
) -> None:
    clear_record_cache()
    before = record_cache_misses()

    sited.fetch()
    assert record_cache_misses() - before == 1

    sited.fetch()
    assert record_cache_misses() - before == 1


def test_reading_the_map_never_builds_the_network(
    sited: MapClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The map route reads the record through the SQL door, never a full `pypsa.Network`
    build.

    Patches `PyPSA.build` on the tool's class, since `load_network` is imported by
    name and a module patch misses it.
    """

    def _boom(self: object, record: object) -> pypsa.Network:
        msg = f"PyPSA.build should never be called, got {record}"
        raise AssertionError(msg)

    monkeypatch.setattr(type(PyPSA), "build", _boom)

    sited.fetch()


def test_a_network_without_a_location_column_maps_every_bus_to_itself() -> None:
    def network() -> pypsa.Network:
        n = pypsa.Network()
        n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
        n.add("Carrier", "AC")
        n.add("Bus", "b0", carrier="AC", x=1.0, y=2.0)
        n.add("Bus", "b1", carrier="AC", x=3.0, y=4.0)
        n.add("Line", "l0", bus0="b0", bus1="b1", s_nom=100.0)
        return n

    body = _map(network)

    assert sorted(body["locations"]["name"]) == ["b0", "b1"]
    assert body["locations"]["name"] == body["locations"]["bus"]


def test_buses_without_coordinates_are_counted_as_dropped() -> None:
    def network() -> pypsa.Network:
        n = pypsa.Network()
        n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
        n.add("Carrier", "AC")
        n.add("Bus", "b0", carrier="AC", x=500.0, y=500.0)
        n.add("Bus", "b1", carrier="AC", x=500.0, y=500.0)
        return n

    body = _map(network)

    assert body["locations"]["name"] == []
    assert body["edges"]["name"] == []
    assert body["dropped"] == 2


def _two_bus_line_network() -> pypsa.Network:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", "AC")
    n.add("Bus", "b0", carrier="AC", x=0.0, y=0.0)
    n.add("Bus", "b1", carrier="AC", x=1.0, y=1.0)
    n.add("Line", "l0", bus0="b0", bus1="b1", s_nom=100.0)
    return n


@pytest.mark.parametrize(
    ("wkt", "expected"),
    [
        pytest.param(
            "LINESTRING (0 1, 0.5 1.5, 2 3)",
            [[0.0, 1.0], [0.5, 1.5], [2.0, 3.0]],
            id="linestring",
        ),
        pytest.param(
            "LINESTRING Z (0 0 5, 1 1 6)", [[0.0, 0.0], [1.0, 1.0]], id="3d-drops-the-z"
        ),
        pytest.param(
            "MULTILINESTRING ((0 0, 0.5 0.5), (0.5 0.5, 1 1))",
            [[0.0, 0.0], [0.5, 0.5], [1.0, 1.0]],
            id="mergeable-multilinestring",
        ),
        pytest.param(
            "MULTILINESTRING ((0 0, 0.5 0.5), (5 5, 6 6))",
            None,
            id="unmergeable-multilinestring",
        ),
        pytest.param("not a geometry", None, id="invalid"),
        # What a netCDF round trip makes of a missing geometry.
        pytest.param("", None, id="empty"),
    ],
)
def test_a_wkt_line_reads_as_vertex_pairs_or_null(
    wkt: str, expected: list[list[float]] | None, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("WARNING"):
        assert geo._parse_line_geometry("l0", wkt) == expected

    # Only a value that should have parsed is worth a warning.
    assert bool(caplog.records) is (wkt == "not a geometry")


def test_an_edge_carries_the_geometry_of_its_line() -> None:
    def network() -> pypsa.Network:
        n = _two_bus_line_network()
        n.add("Line", "l1", bus0="b0", bus1="b1", s_nom=100.0)
        n.lines["geometry"] = ["LINESTRING (0 1, 0.5 1.5, 2 3)", ""]
        return n

    edges = _map(network)["edges"]

    assert dict(zip(edges["name"], edges["geometry"], strict=True)) == {
        "l0": [[0.0, 1.0], [0.5, 1.5], [2.0, 3.0]],
        "l1": None,
    }
    # The sited network's lines have no geometry column at all.
    assert _map(_sited_network)["edges"]["geometry"] == [None] * 3


# --- the geometry limit ------------------------------------------------------

# 21 bytes each.
_WKT = ["LINESTRING (0 0, 1 1)", "LINESTRING (1 1, 0 0)"]


def _geometry_network() -> pypsa.Network:
    n = _two_bus_line_network()
    n.add("Line", "l1", bus0="b0", bus1="b1", s_nom=100.0)
    n.lines["geometry"] = _WKT
    n.add("Carrier", "H2")
    n.add("Bus", "h0", carrier="H2", x=0.0, y=1.0)
    return n


@pytest.mark.parametrize(("limit", "status"), [(41, 422), (42, 200)])
def test_line_geometry_over_the_limit_is_refused(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, limit: int, status: int
) -> None:
    monkeypatch.setattr(geo, "MAX_GEOMETRY_BYTES", limit)
    record = recorded_copy(_geometry_network)

    # No line joins H2 buses, and the limit still counts every line.
    res = record.get(TestClient(app), "map", carrier="H2")

    assert res.status_code == status, res.text
    if status == 422:
        assert res.json()["detail"] == (
            "The Line geometry is over the map's limit of 41 bytes"
        )


def test_a_large_link_geometry_does_not_refuse_the_map(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    def network() -> pypsa.Network:
        n = _geometry_network()
        n.add("Link", "k0", bus0="b0", bus1="b1", p_nom=1.0)
        n.links["geometry"] = ["LINESTRING (0 0, 1 1, 2 2, 3 3)"]
        return n

    monkeypatch.setattr(geo, "MAX_GEOMETRY_BYTES", 42)

    res = recorded_copy(network).get(TestClient(app), "map")

    assert res.status_code == 200, res.text
    edges = res.json()["edges"]
    assert dict(zip(edges["name"], edges["geometry"], strict=True))["k0"] is None


# --- multi-period and stochastic records are refused -----------------------

_REFUSAL = (
    "the record has several investment periods or scenarios; "
    "this read serves a single-period deterministic record"
)


def _stochastic_network() -> pypsa.Network:
    n = _two_bus_line_network()
    n.set_scenarios({"low": 0.5, "high": 0.5})
    return n


@pytest.mark.parametrize(
    "build", [two_period_network, _stochastic_network], ids=["periods", "scenarios"]
)
def test_a_record_with_a_second_axis_serves_its_tables_and_no_map(
    app: FastAPI, build: Callable[[], pypsa.Network]
) -> None:
    client, record = TestClient(app), recorded_copy(build)

    for route, params in {
        "map": {},
        "map/snapshots": {},
        "map/sources": {},
        "map/values": {"target": "bus", "source": "s:installed_capacity"},
    }.items():
        res = record.get(client, route, **params)
        assert res.status_code == 422, (route, res.text)
        assert res.json()["detail"] == _REFUSAL

    page = record.get(client, "components/Bus")
    assert page.status_code == 200
    with open_record(record.record_dir) as reader:
        count = reader.query(f"SELECT count(*) AS n FROM {reader.static_view('Bus')}")
    assert int(count["n"].iloc[0]) > 0
