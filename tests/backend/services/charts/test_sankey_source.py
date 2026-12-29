"""The sankey source: flows from the engine's energy balance."""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd
import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.services.charts import aggregate
from pypsa_app.backend.services.charts.registry import SOURCES
from pypsa_app.backend.services.charts.sources import sankey as sankey_source
from pypsa_app.backend.services.charts.sources.sankey import (
    Edge,
    break_cycles,
    find_cycle,
)
from pypsa_app.backend.workdir.record import write_network_record
from recordstats import (
    StatisticsFrame,
    StatisticsQuery,
    compute_statistics,
    is_mass_unit,
)
from tests.backend.services.charts.helpers import (
    per_fixture,
    render_payload,
    sankey_unit_record,
)
from tests.recordstats.fixtures import group_of
from tests.recordstats.networks import timed_network

if TYPE_CHECKING:
    from pathlib import Path

    from tests.recordstats.fixtures import FixtureStore

FIXTURES = per_fixture("ac_dc_meshed", "storage_hvdc", "model_energy")


def render(store: FixtureStore, fixture: str, **params: Any) -> dict[str, Any]:
    f = store.get(fixture)
    return render_payload("sankey", params, f.records, f.networks).model_dump()


def nodes(spec: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {n["name"]: n for n in spec["data"]["nodes"]}


def links(spec: dict[str, Any]) -> list[dict[str, Any]]:
    return spec["data"]["links"]


def engine_supply(
    store: FixtureStore, fixture: str, *, skip: frozenset[str] = frozenset()
) -> dict[tuple[str, str], float]:
    """The engine's positive `(carrier, bus_carrier)` rows, summed over time.

    Rows whose bus carrier is in `skip` are left out, and so are those under
    the source's float-noise floor (1e-9 of the remaining total flow).
    """
    f = store.get(fixture)
    query = StatisticsQuery(
        metric="energy_balance",
        networks=f.networks,
        groupby=["carrier", "bus_carrier"],
        groupby_time="sum",
    )
    frame = compute_statistics(query, f.records).frame
    frame = frame[~frame["bus_carrier"].isin(skip)]
    rows = frame[frame["value"] > 1e-9 * frame["value"].abs().sum()]
    return {
        (str(c), str(b)): float(v)
        for c, b, v in zip(
            rows["carrier"], rows["bus_carrier"], rows["value"], strict=True
        )
    }


def drawn_supply(spec: dict[str, Any]) -> dict[tuple[str, str], float]:
    """Links from the carrier's own node into a bus node (or its `back to` leaf)."""
    node = nodes(spec)
    drawn: dict[tuple[str, str], float] = {}
    for link in [*links(spec), *spec["data"]["returns"]]:
        target = link["target"]
        # a renamed source (`gas supply`, `X net discharge`) maps back to its carrier
        if (
            node[link["source"]]["id"] == link["carrier"]
            and node[link["target"]]["dimension"] == "bus_carrier"
        ):
            key = (link["carrier"], target)
            drawn[key] = drawn.get(key, 0.0) + link["value"]
    return drawn


def test_registered_after_attribute() -> None:
    names = list(SOURCES)
    assert names.index("sankey") < names.index("cost_treemap")
    assert names.index("cost_treemap") < names.index("capacity_map")
    assert names.index("attribute") < names.index("sankey")


@pytest.mark.parametrize("fixture", FIXTURES)
def test_supply_flows_equal_engine_supply(
    stats_fixtures: FixtureStore, fixture: str
) -> None:
    spec = render(stats_fixtures, fixture, threshold=0, merge_chains=False)
    drawn = drawn_supply(spec)
    expected = engine_supply(stats_fixtures, fixture)
    assert drawn.keys() == expected.keys()
    for key, value in expected.items():
        assert drawn[key] == pytest.approx(value, rel=1e-12, abs=1e-9)
    assert sum(drawn.values()) == pytest.approx(
        sum(expected.values()), rel=1e-12, abs=1e-9
    )


@group_of("storage_hvdc")
def test_every_node_carries_its_dimension_and_raw_id(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render(stats_fixtures, "storage_hvdc", merge_chains=False)
    assert spec["data"]["kind"] == "sankey"
    names = nodes(spec)
    for node in names.values():
        # a node named apart from its carrier (`battery net charge`) keeps the raw id
        assert node["name"].startswith(node["id"])
        assert node["dimension"] in {"carrier", "bus_carrier"}
    for link in links(spec):
        assert link["source"] in names
        assert link["target"] in names
        assert link["carrier"] in spec["carriers"] or link["carrier"] == "unassigned"
    assert set(names) >= {"wind", "AC", "battery net charge"}
    assert names["AC"]["dimension"] == "bus_carrier"
    assert names["battery net charge"] == {
        "name": "battery net charge",
        "dimension": "carrier",
        "id": "battery",
        "members": [],
    }
    assert links(spec) == sorted(
        links(spec), key=lambda x: (-x["value"], x["source"], x["target"])
    )


@pytest.mark.parametrize("fixture", FIXTURES)
def test_flows_always_carry_an_energy_unit(
    stats_fixtures: FixtureStore, fixture: str
) -> None:
    # Buses without a unit, or split between MWh_el and MWh_th, read as MWh, so
    # the client can scale the labels to TWh instead of printing bare numbers.
    unit = render(stats_fixtures, fixture)["unit"]
    assert unit is not None
    assert unit.startswith("MWh")


@group_of("model_energy")
def test_focus_keeps_only_edges_touching_it(stats_fixtures: FixtureStore) -> None:
    spec = render(stats_fixtures, "model_energy", bus_carrier="hydrogen", threshold=0)
    focused = links(spec)
    assert focused
    assert all("hydrogen" in (x["source"], x["target"]) for x in focused)
    full = render(stats_fixtures, "model_energy", threshold=0)
    assert len(links(full)) > len(focused)


@group_of("model_energy")
def test_conversion_loop_is_broken_and_noted(stats_fixtures: FixtureStore) -> None:
    # electricity -> electrolysis -> hydrogen -> turbine -> electricity
    spec = render(stats_fixtures, "model_energy", threshold=0)
    assert any(n.startswith("loop broken") for n in spec["notes"])
    edges = [Edge(x["source"], x["target"], x["value"], "c") for x in links(spec)]
    assert find_cycle(edges) is None
    assert spec["data"]["returns"]
    assert not any(n.startswith("back to ") for n in nodes(spec))


@group_of("storage_hvdc")
def test_unknown_focus_is_refused(stats_fixtures: FixtureStore) -> None:
    with pytest.raises(UnprocessableError, match="bus_carrier"):
        render(stats_fixtures, "storage_hvdc", bus_carrier="nope")


@group_of("storage_hvdc")
def test_threshold_drops_small_flows_and_notes_them(
    stats_fixtures: FixtureStore,
) -> None:
    spec = render(stats_fixtures, "storage_hvdc", threshold=0.1)
    assert all(x["source"] != "gas" and x["target"] != "gas" for x in links(spec))
    assert any("left out" in n for n in spec["notes"])
    assert not any(re.search(r"\d\.\d{4,}|\d{6,}", n) for n in spec["notes"])


def test_cycle_returns_the_weakest_edge_and_keeps_every_flow() -> None:
    edges = [
        Edge("a", "b", 5.0, "x"),
        Edge("b", "c", 4.0, "x"),
        Edge("c", "a", 1.0, "y"),
        Edge("c", "d", 3.0, "y"),
    ]
    assert find_cycle(edges) is not None
    kept, returns, notes = break_cycles(edges)
    assert find_cycle(kept) is None
    assert returns == [Edge("c", "a", 1.0, "y")]
    assert not any("back to" in e.target for e in [*kept, *returns])
    assert sum(e.value for e in [*kept, *returns]) == sum(e.value for e in edges)
    assert len(notes) == 1
    assert "{carrier:c} -> {carrier:a}" in notes[0]
    assert notes[0].endswith(", drawn as a return pipe below the diagram")


def test_equal_cuts_merge_into_one_return() -> None:
    edges = [
        Edge("a", "b", 5.0, "x"),
        Edge("b", "a", 1.0, "x"),
        Edge("b", "c", 5.0, "x"),
        Edge("c", "b", 2.0, "x"),
    ]
    # cut b->a (1.0), then c->b (2.0), different edges, not merged
    _kept, returns, _notes = break_cycles(edges)
    assert sorted((e.source, e.target, e.value) for e in returns) == [
        ("b", "a", 1.0),
        ("c", "b", 2.0),
    ]
    twin = [
        Edge("a", "b", 9.0, "x"),
        Edge("b", "a", 1.0, "x"),
        Edge("b", "a", 2.0, "x"),
    ]
    kept, returns, _notes = break_cycles(twin)
    assert returns == [Edge("b", "a", 3.0, "x")]
    assert kept == [Edge("a", "b", 9.0, "x")]


@pytest.mark.parametrize(
    ("edges", "bus_carriers", "present", "absent"),
    [
        (
            [Edge("a", "b", 2156758815.0, "x"), Edge("b", "a", 3156758815.0, "x")],
            frozenset(),
            ["(2.16 PWh)"],
            ["2156758815"],
        ),
        (
            [Edge("AC", "b", 2.0, "x"), Edge("b", "AC", 1.0, "x")],
            frozenset({"AC"}),
            ["{bus_carrier:AC}", "{carrier:b}"],
            [],
        ),
    ],
    ids=["compact_amount", "typed_names"],
)
def test_loop_note_reads_compact_amounts_and_typed_names(
    edges: list[Edge],
    bus_carriers: frozenset[str],
    present: list[str],
    absent: list[str],
) -> None:
    _kept, _returns, notes = break_cycles(edges, "MWh", bus_carriers)
    for text in present:
        assert text in notes[0]
    for text in absent:
        assert text not in notes[0]


def test_same_name_generator_and_load_do_not_cancel() -> None:
    rows = [("rest", "heat", "heat", 5.0), ("rest", "heat", "heat", -3.0)]
    edges, _raw, _ports, _noise = sankey_source._edges(rows)
    assert {(e.source, e.target): e.value for e in edges} == {
        ("heat supply", "heat"): 5.0,
        ("heat", "heat load"): 3.0,
    }


@group_of("carbon_management")
def test_large_network_excludes_mass_and_keeps_self_named_flows(
    stats_fixtures: FixtureStore,
) -> None:
    fixture = "carbon_management"
    f = stats_fixtures.get(fixture)
    mass = {
        carrier
        for carrier, unit in sankey_source._bus_metadata(f.records[0]).values()
        if is_mass_unit(unit)
    }
    assert mass
    spec = render(stats_fixtures, fixture, threshold=0, merge_chains=False)
    names = set(nodes(spec))
    assert not names & set(mass)
    assert any(c in n and "not energy" in n for c in mass for n in spec["notes"])
    assert any(
        n.endswith((" supply", " load", " losses", " net charge", " net discharge"))
        for n in names
    )
    drawn = drawn_supply(spec)
    expected = engine_supply(stats_fixtures, fixture, skip=frozenset(mass))
    # a self-named key mixes components (and a link's own port is not drawn),
    # so exact parity is for the keys whose carrier differs from the bus carrier
    plain = {k: v for k, v in expected.items() if k[0] != k[1]}
    assert {k for k in drawn if k[0] != k[1]} == plain.keys()
    for key, value in plain.items():
        assert drawn[key] == pytest.approx(value, rel=1e-9, abs=1e-9)
    assert ("gas", "gas") in drawn
    assert "gas supply" in names


@group_of("model_energy")
def test_energy_networks_have_no_mass_bus_carriers(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("model_energy")
    assert not any(
        is_mass_unit(unit)
        for _, unit in sankey_source._bus_metadata(f.records[0]).values()
    )


@group_of("ac_dc_meshed")
def test_empty_and_missing_names_are_one_label(
    stats_fixtures: FixtureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    frame = pd.DataFrame(
        {
            "carrier": ["", np.nan, "wind", None],
            "bus_carrier": ["AC", "AC", "", np.nan],
            "value": [1.0, 2.0, 3.0, 4.0],
        }
    )
    monkeypatch.setattr(
        aggregate,
        "compute_statistics",
        lambda _q, _r: StatisticsFrame(frame, "MWh", ("carrier", "bus_carrier")),
    )
    f = stats_fixtures.get("ac_dc_meshed")
    pair, _unit = aggregate.pair_frame(
        "energy_balance", ("carrier", "bus_carrier"), f.records, f.networks
    )
    got = {(c, b): v for c, b, v in pair.itertuples(index=False)}
    assert got == {
        ("unassigned", "AC"): 3.0,
        ("wind", "unassigned"): 3.0,
        ("unassigned", "unassigned"): 4.0,
    }
    assert "nan" not in {c for c, _ in got} | {b for _, b in got}


@pytest.mark.parametrize(
    ("fixture", "axis"),
    [
        pytest.param("multi_period", "periods", marks=group_of("multi_period")),
        pytest.param(
            "stochastic_nominal", "scenarios", marks=group_of("stochastic_nominal")
        ),
    ],
)
def test_a_network_with_several_totals_is_refused(
    stats_fixtures: FixtureStore, fixture: str, axis: str
) -> None:
    with pytest.raises(UnprocessableError, match=f"several {axis}"):
        render(stats_fixtures, fixture)


def test_cross_carrier_line_loss_reads_net_losses() -> None:
    rows = [("passive", "AC line", "AC", -4.0), ("passive", "AC", "AC", -1.0)]
    edges, raw, _ports, _noise = sankey_source._edges(rows)
    drawn = {(e.source, e.target): e.value for e in edges}
    assert drawn == {("AC", "AC line net losses"): 4.0, ("AC", "AC losses"): 1.0}
    assert raw["AC line net losses"] == "AC line"


def test_noise_floor_rows_are_counted() -> None:
    rows = [("rest", "wind", "AC", 100.0), ("rest", "solar", "AC", 1e-12)]
    edges, _raw, _ports, noise = sankey_source._edges(rows)
    assert len(edges) == 1
    assert noise[0] == 1
    assert noise[1] == pytest.approx(1e-12)


@group_of("ac_dc_meshed")
def test_float_noise_is_neither_drawn_nor_noted(
    stats_fixtures: FixtureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = stats_fixtures.get("ac_dc_meshed")
    buses = sankey_source._bus_metadata(f.records[0])
    ac = next(bus for bus, (carrier, _) in buses.items() if carrier == "AC")
    frame = pd.DataFrame(
        {
            "carrier": ["wind", "solar"],
            "bus": [ac, ac],
            "value": [100.0, 1e-12],
        }
    )
    calls: list[int] = []

    def fake(_q: object, _r: object) -> StatisticsFrame:
        calls.append(1)
        part = frame.iloc[:0] if len(calls) > 1 else frame
        return StatisticsFrame(part, "MWh", ("carrier", "bus"))

    monkeypatch.setattr(aggregate, "compute_statistics", fake)
    spec = render(stats_fixtures, "ac_dc_meshed", threshold=0)
    assert "solar" not in nodes(spec)
    assert spec["notes"] == []


def test_flow_between_two_major_bus_carriers_is_never_pooled() -> None:
    # the 5 sent from AC to gas for industry is under a tenth of either bus
    edges = [
        Edge("wind", "AC", 100.0, "wind"),
        Edge("AC", "demand", 95.0, "demand"),
        Edge("AC", "gas for industry", 5.0, "gas for industry"),
        Edge("gas", "gas for industry", 95.0, "gas"),
        Edge("gas for industry", "industry", 100.0, "industry"),
    ]
    raw: dict[str, str] = {}
    pooling = sankey_source._pool_small(edges, {"AC", "gas for industry"}, 0.1, raw)
    assert pooling.edges == edges
    assert (pooling.pooled, pooling.left_out, pooling.minor, raw) == (0, 0, (), {})


def test_converter_between_two_major_bus_carriers_is_never_pooled() -> None:
    # 3 through a converter is under a tenth of either bus, as a direct edge
    # it would be kept, so through the converter it is too
    edges = [
        Edge("wind", "AC", 200.0, "wind"),
        Edge("AC", "demand", 197.0, "demand"),
        Edge("AC", "heat pump", 3.0, "heat pump"),
        Edge("heat pump", "heat", 3.0, "heat pump"),
        Edge("boiler", "heat", 197.0, "boiler"),
        Edge("heat", "heat demand", 200.0, "heat demand"),
    ]
    pooling = sankey_source._pool_small(edges, {"AC", "heat"}, 0.1, {})
    assert pooling.edges == edges


def test_converter_into_a_minor_bus_carrier_pools_on_the_major_side() -> None:
    # the battery's 100 is minor next to the 10000 gas bus, so the 100 AC
    # sends its charger pools as AC other use, not a dead-end charger node
    edges = [
        Edge("wind", "AC", 300.0, "wind"),
        Edge("AC", "demand", 200.0, "demand"),
        Edge("AC", "charger", 100.0, "charger"),
        Edge("charger", "battery", 90.0, "charger"),
        Edge("battery", "battery load", 90.0, "battery"),
        Edge("gas supply", "gas", 10000.0, "gas"),
        Edge("gas", "industry", 10000.0, "industry"),
    ]
    raw: dict[str, str] = {}
    pooling = sankey_source._pool_small(edges, {"AC", "battery", "gas"}, 0.02, raw)
    drawn = {(e.source, e.target): e.value for e in pooling.edges}
    assert drawn == {
        ("wind", "AC"): 300.0,
        ("AC", "demand"): 200.0,
        ("AC", "AC other use"): 100.0,
        ("gas supply", "gas"): 10000.0,
        ("gas", "industry"): 10000.0,
    }
    assert pooling.minor == ("battery",)


def test_a_load_on_a_minor_bus_carrier_too_is_no_converter() -> None:
    # commercial draws from AC and from the minor heat bus: both flows end in
    # it, nothing crosses, so AC's 100 stays a named load
    edges = [
        Edge("wind", "AC", 300.0, "wind"),
        Edge("AC", "demand", 200.0, "demand"),
        Edge("AC", "commercial", 100.0, "commercial"),
        Edge("boiler", "heat", 90.0, "boiler"),
        Edge("heat", "commercial", 90.0, "commercial"),
        Edge("gas supply", "gas", 10000.0, "gas"),
        Edge("gas", "industry", 10000.0, "industry"),
    ]
    pooling = sankey_source._pool_small(edges, {"AC", "heat", "gas"}, 0.02, {})
    drawn = {(e.source, e.target) for e in pooling.edges}
    assert ("AC", "commercial") in drawn
    assert pooling.minor == ("heat",)


def test_bus_carrier_out_of_focus_is_not_folded() -> None:
    edges = [Edge("wind", "AC", 100.0, "wind"), Edge("AC", "demand", 100.0, "demand")]
    pooling = sankey_source._pool_small(edges, {"AC", "H2"}, 0.02, {})
    assert pooling.minor == ()
    assert pooling.edges == edges


def test_minor_bus_carrier_folds_into_its_neighbours_other() -> None:
    # a home battery: 15 in from AC through a charger, 12 back through a
    # discharger; its own 15 is under a tenth of AC's 115, so its chain goes
    edges = [
        Edge("wind", "AC", 200.0, "wind"),
        Edge("AC", "charger", 15.0, "charger"),
        Edge("charger", "battery", 15.0, "charger"),
        Edge("battery", "discharger", 12.0, "discharger"),
        Edge("discharger", "AC", 12.0, "discharger"),
        Edge("AC", "demand", 180.0, "demand"),
        Edge("AC", "tiny", 10.0, "tiny"),
    ]
    raw: dict[str, str] = {}
    pooling = sankey_source._pool_small(edges, {"AC", "battery"}, 0.1, raw)
    drawn = {(e.source, e.target): e.value for e in pooling.edges}
    # the battery's 15 is under a tenth of AC's 212: what AC sends it pools
    # with the other small use (25, shown); what comes back (12) pools alone,
    # stays under AC's 21.2 and is left out, as are the battery's own flows
    assert drawn == {
        ("wind", "AC"): 200.0,
        ("AC", "AC other use"): 25.0,
        ("AC", "demand"): 180.0,
    }
    assert pooling.minor == ("battery",)
    assert (pooling.pooled, pooling.pooled_total) == (2, 25.0)
    assert (pooling.left_out, pooling.left_out_total) == (3, 39.0)
    assert raw == {"AC other use": "AC"}


def test_focused_namesake_converter_keeps_its_port() -> None:
    # focused on biomass the heat row is gone, the link's buses still say
    # the biomass plant converts rather than being the bus itself
    rows = [
        ("rest", "biomass", "biomass", 100.0),
        ("link", "biomass", "biomass", -100.0),
    ]
    edges, _raw, own_ports, _noise = sankey_source._edges(
        rows, {"biomass", "heat"}, {"biomass": {"biomass", "heat"}}
    )
    assert ("biomass", "biomass conversion") in {(e.source, e.target) for e in edges}
    assert own_ports == 0


def test_self_named_flows_stay_drawn_under_their_own_nodes() -> None:
    rows = [
        ("rest", "gas", "gas", 5.0),  # the fossil gas generator on the gas bus
        ("rest", "rural heat", "rural heat", -3.0),  # a load on its own bus
        ("storage", "battery", "battery", 2.0),
        ("storage", "hydrogen", "AC", -1.0),
        ("link", "oil", "oil", 4.0),  # the bus's own port
        ("link", "biomass", "biomass", -6.0),  # a plant named like its fuel bus
        ("link", "biomass", "AC", 3.0),
        ("link", "boiler", "gas", -5.0),
        ("link", "lossless", "AC", 1e-12),
        ("passive", "AC", "AC", -4.0),  # a line's loss, not an AC load
        ("passive", "DC", "DC", -1.0),
    ]
    edges, raw, own_ports, _noise = sankey_source._edges(rows)
    drawn = {(e.source, e.target): e.value for e in edges}
    assert drawn == {
        ("gas supply", "gas"): 5.0,
        ("rural heat", "rural heat load"): 3.0,
        ("battery net discharge", "battery"): 2.0,
        ("AC", "hydrogen net charge"): 1.0,
        ("gas", "boiler"): 5.0,
        ("biomass", "biomass conversion"): 6.0,
        ("biomass conversion", "AC"): 3.0,
        ("AC", "AC losses"): 4.0,
        ("DC", "DC losses"): 1.0,
    }
    assert own_ports == 1
    assert raw["gas supply"] == "gas"
    assert raw["biomass conversion"] == "biomass"
    assert raw["hydrogen net charge"] == "hydrogen"
    assert all(
        e.carrier == raw.get(n, n)
        for e in edges
        for n in (e.source, e.target)
        if n != e.carrier and n in raw
    )


def test_load_named_like_another_bus_carrier_keeps_its_own_node() -> None:
    # GB: the loads on the AC buses carry the carrier `electricity`, which is
    # also the market buses' bus carrier; the load must not merge into that bus
    rows = [
        ("rest", "wind", "AC", 5.0),
        ("rest", "electricity", "AC", -5.0),
        ("rest", "local_market", "electricity", 3.0),
        ("link", "interconnector", "electricity", -3.0),
        ("link", "interconnector", "AC", 2.9),
    ]
    edges, raw, _ports, _noise = sankey_source._edges(rows)
    drawn = {(e.source, e.target): e.value for e in edges}
    assert ("AC", "electricity load") in drawn
    assert ("AC", "electricity") not in drawn
    assert raw["electricity load"] == "electricity"
    # a link named like another bus carrier still chains through that bus
    assert ("electricity", "interconnector") in drawn
    assert ("interconnector", "AC") in drawn


def _keys(edges: list[Edge], buses: set[str]) -> dict[str, tuple[str, str]]:
    """Each node's colorKey as the source assigns it: a bus by its own name,
    a renamed node (`gas supply`) by the carrier its name starts with."""
    keys: dict[str, tuple[str, str]] = {}
    for e in edges:
        for node in (e.source, e.target):
            if node in buses:
                keys[node] = ("bus_carrier", node)
            else:
                named = [b for b in buses if node.startswith(f"{b} ")]
                raw = max(named, key=len, default=node)
                keys[node] = ("carrier", raw)
    return keys


def _merge(
    edges: list[Edge], buses: set[str]
) -> tuple[dict[tuple[str, str], float], dict[str, list[str]]]:
    merged, members = sankey_source.merge_chains(edges, _keys(edges, buses), buses)
    drawn: dict[tuple[str, str], float] = {}
    for e in merged:
        drawn[e.source, e.target] = drawn.get((e.source, e.target), 0.0) + e.value
    return drawn, members


def test_a_loop_is_not_merged_away() -> None:
    # A sends only into the loop and B is fed only by it: every step but the
    # one back into A joins, and merging them would drop the loop
    edges = [
        Edge("wind", "A", 10.0, "wind"),
        Edge("A", "to B", 10.0, "to B"),
        Edge("to B", "B", 9.0, "to B"),
        Edge("B", "to A", 9.0, "to A"),
        Edge("to A", "A", 8.0, "to A"),
    ]
    drawn, members = _merge(edges, {"A", "B"})
    assert drawn == {(e.source, e.target): e.value for e in edges}
    assert members == {}


def test_merge_draws_a_one_to_one_chain_as_its_bus() -> None:
    # oil primary supply -> oil primary -> oil refining -> oil, which more feed
    buses = {"oil primary", "oil"}
    drawn, members = _merge(
        [
            Edge("oil primary supply", "oil primary", 10.0, "oil primary"),
            Edge("oil primary", "oil refining", 10.0, "oil refining"),
            Edge("oil refining", "oil", 9.0, "oil refining"),
            Edge("biomass to liquid", "oil", 2.0, "biomass to liquid"),
            Edge("oil", "kerosene", 6.0, "kerosene"),
            Edge("oil", "naphtha", 5.0, "naphtha"),
        ],
        buses,
    )
    assert drawn == {
        ("oil primary", "oil"): 9.0,
        ("biomass to liquid", "oil"): 2.0,
        ("oil", "kerosene"): 6.0,
        ("oil", "naphtha"): 5.0,
    }
    assert members == {"oil primary": ["oil primary supply", "oil refining"]}


def test_merge_keeps_a_whole_flow_as_a_flow() -> None:
    # nothing else touches this chain: it splits after its first bus carrier
    buses = {"coal", "coal for industry"}
    drawn, members = _merge(
        [
            Edge("coal supply", "coal", 4.0, "coal"),
            Edge("coal", "coal for industry", 4.0, "coal for industry"),
            Edge("coal for industry", "coal for industry load", 4.0, "coal"),
        ],
        buses,
    )
    assert drawn == {("coal", "coal for industry"): 4.0}
    assert members == {
        "coal": ["coal supply"],
        "coal for industry": ["coal for industry load"],
    }


def test_merge_names_a_chain_by_the_demand_it_ends_in() -> None:
    buses = {"low voltage", "EV battery"}
    drawn, members = _merge(
        [
            Edge("solar", "low voltage", 8.0, "solar"),
            Edge("low voltage", "BEV charger", 3.0, "BEV charger"),
            Edge("low voltage", "electricity", 5.0, "electricity"),
            Edge("BEV charger", "EV battery", 3.0, "BEV charger"),
            Edge("EV battery", "land transport EV", 3.0, "land transport EV"),
        ],
        buses,
    )
    assert ("low voltage", "land transport EV") in drawn
    assert members["land transport EV"] == ["BEV charger", "EV battery"]


def test_merge_joins_the_steps_the_convention_letters_alike() -> None:
    # the distribution grid link and the low voltage bus read "Distribution
    # grid"; rooftop solar also feeds the bus, so this is not one-to-one
    buses = {"AC", "low voltage"}
    drawn, members = _merge(
        [
            Edge("wind", "AC", 6.0, "wind"),
            Edge("solar", "AC", 3.0, "solar"),
            Edge("AC", "electricity distribution grid", 6.0, "grid"),
            Edge("AC", "AC load", 3.0, "AC"),
            Edge("electricity distribution grid", "low voltage", 6.0, "grid"),
            Edge("solar rooftop", "low voltage", 2.0, "solar rooftop"),
            Edge("low voltage", "electricity", 5.0, "electricity"),
            Edge("low voltage", "heat pump", 3.0, "heat pump"),
        ],
        buses,
    )
    assert drawn[("AC", "low voltage")] == 6.0
    assert members == {"low voltage": ["electricity distribution grid"]}


def test_merge_keeps_a_bus_and_its_load_apart_when_the_bus_feeds_more() -> None:
    buses = {"gas"}
    drawn, members = _merge(
        [
            Edge("gas supply", "gas", 5.0, "gas"),
            Edge("biogas", "gas", 1.0, "biogas"),
            Edge("gas", "gas load", 2.0, "gas"),
            Edge("gas", "boiler", 4.0, "boiler"),
        ],
        buses,
    )
    assert members == {}
    assert len(drawn) == 4


def test_merge_leaves_a_loop_drawable() -> None:
    # electricity -> electrolysis -> hydrogen -> turbine -> electricity: the
    # chain folds into hydrogen, and the loop it closes is still cut as an arc
    buses = {"AC", "H2"}
    edges = [
        Edge("wind", "AC", 10.0, "wind"),
        Edge("AC", "electrolysis", 4.0, "electrolysis"),
        Edge("electrolysis", "H2", 3.0, "electrolysis"),
        Edge("H2", "turbine", 3.0, "turbine"),
        Edge("turbine", "AC", 1.5, "turbine"),
        Edge("AC", "AC load", 7.5, "AC"),
    ]
    merged, members = sankey_source.merge_chains(edges, _keys(edges, buses), buses)
    assert members == {"H2": ["electrolysis", "turbine"]}
    assert all(e.source != e.target for e in merged)
    kept, returns, _notes = break_cycles(merged)
    assert find_cycle(kept) is None
    assert len(returns) == 1


def test_merge_never_folds_away_a_source() -> None:
    # wind alone feeds AC: it is what produces, so it stays drawn
    buses = {"AC"}
    drawn, members = _merge(
        [
            Edge("wind", "AC", 10.0, "wind"),
            Edge("AC", "AC load", 8.0, "AC"),
            Edge("AC", "battery net charge", 2.0, "battery"),
        ],
        buses,
    )
    assert members == {}
    assert ("wind", "AC") in drawn


@group_of("ac_dc_meshed")
def test_pooled_small_flows_keep_every_bus_carrier_balanced(
    stats_fixtures: FixtureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    # AC: 93 in from wind, 2 + 4 from two small generators; 90 out to a load,
    # 4.5 + 4.5 to two small links. The threshold is measured against AC's own
    # 99, not the network: the small flows pool per side and AC stays balanced.
    f = stats_fixtures.get("ac_dc_meshed")
    buses = sankey_source._bus_metadata(f.records[0])
    ac = next(bus for bus, (carrier, _) in buses.items() if carrier == "AC")
    frame = pd.DataFrame(
        {
            "carrier": ["wind", "ror", "oil", "demand", "heat pump", "electrolysis"],
            "bus": [ac] * 6,
            "value": [93.0, 2.0, 4.0, -90.0, -4.5, -4.5],
        }
    )
    calls: list[int] = []

    def fake(_q: object, _r: object) -> StatisticsFrame:
        calls.append(1)
        part = frame if len(calls) == 1 else frame.iloc[:0]
        return StatisticsFrame(part, "MWh", ("carrier", "bus"))

    monkeypatch.setattr(aggregate, "compute_statistics", fake)
    spec = render(stats_fixtures, "ac_dc_meshed", threshold=0.05)
    drawn = links(spec)
    into = {x["source"]: x["value"] for x in drawn if x["target"] == "AC"}
    out = {x["target"]: x["value"] for x in drawn if x["source"] == "AC"}
    assert into == {"wind net discharge": 93.0, "AC other supply": 6.0}
    assert out == {"demand net charge": 90.0, "AC other use": 9.0}
    assert sum(into.values()) == pytest.approx(sum(out.values()))
    assert nodes(spec)["AC other supply"]["id"] == "AC"
    assert any(
        n.startswith("4 small flows, each under 5%") and "pooled as other" in n
        for n in spec["notes"]
    ), spec["notes"]


@pytest.mark.parametrize(
    ("other_unit", "value", "unit"),
    [
        ("GWh", 1002.0, "MWh"),
        # PyPSA-Eur's fuel buses and its land transport oil buses.
        ("MWh_LHV", 3.0, "MWh"),
        ("land transport", 3.0, "MWh"),
        ("m³", 3.0, None),
    ],
)
def test_bus_units_are_applied_before_summing_carrier_flows(
    tmp_path: Path, other_unit: str, value: float, unit: str | None
) -> None:
    record = sankey_unit_record(tmp_path / "n.record", other_unit, with_load=True)
    spec = render_payload("sankey", {"threshold": 0}, [record], ["n"]).model_dump()
    assert spec["unit"] == unit
    assert {
        (link["source"], link["target"]): link["value"]
        for link in [*links(spec), *spec["data"]["returns"]]
    } == {
        ("wind", "AC"): value,
        ("AC", "wind"): 1.0,
    }


def test_rows_run_by_sector_then_throughput() -> None:
    rows = [
        ("rest", "boiler", "urban central heat", -5.0),
        ("rest", "wind", "AC", 50.0),
        ("rest", "solar", "AC", 80.0),
        ("rest", "electrolysis", "H2", 3.0),
    ]
    sankey_source._sort_rows(rows)
    assert [r[1] for r in rows] == ["solar", "wind", "boiler", "electrolysis"]


def test_carrier_less_members_are_the_bus_carriers_own() -> None:
    rows = [
        ("rest", "unassigned", "AC", -5.0),
        ("link", "unassigned", "AC", 2.0),
        ("rest", "wind", "AC", 3.0),
    ]
    assert sankey_source._own_flows(rows) == 1
    assert rows[0] == ("rest", "AC", "AC", -5.0)
    assert rows[1] == ("link", "unassigned", "AC", 2.0)


@group_of("carbon_management")
def test_merged_sankey_lists_what_each_node_took_in(
    stats_fixtures: FixtureStore,
) -> None:
    every = render(stats_fixtures, "carbon_management", merge_chains=False)
    merged = render(stats_fixtures, "carbon_management")
    names = set(nodes(merged))
    taken = [m for n in nodes(merged).values() for m in n["members"]]
    assert taken
    # a merged-away node is drawn nowhere, and the one that took it in is
    assert not names & set(taken)
    assert names < set(nodes(every))
    assert all(n["members"] == [] for n in nodes(every).values())


def test_a_long_chain_closed_into_one_cycle_breaks_without_recursion() -> None:
    size = 900
    edges = [Edge(f"n{i}", f"n{(i + 1) % size}", 10.0 + i, "x") for i in range(size)]
    assert find_cycle(edges) is not None
    kept, returns, notes = break_cycles(edges)
    assert find_cycle(kept) is None
    assert returns == [edges[0]]
    assert len(kept) == size - 1
    assert len(notes) == 1


def test_many_independent_two_cycles_break_quickly() -> None:
    pairs = 500
    edges = [
        edge
        for i in range(pairs)
        for edge in (Edge(f"a{i}", f"b{i}", 5.0, "x"), Edge(f"b{i}", f"a{i}", 1.0, "x"))
    ]
    start = time.perf_counter()
    kept, returns, notes = break_cycles(edges)
    assert time.perf_counter() - start < 2.0
    assert find_cycle(kept) is None
    assert len(returns) == len(notes) == pairs


def side_buses_notes(path: Path, side: list[tuple[str, str]]) -> list[str]:
    """Notes over an AC flow of 100 beside a flow of 1 per `(carrier, unit)` bus."""
    n = timed_network()
    for i, (carrier, unit) in enumerate([("AC", "MWh"), *side]):
        p = 1.0 if i else 100.0
        n.add("Bus", f"bus{i}", carrier=carrier, unit=unit)
        n.add("Generator", f"gen{i}", bus=f"bus{i}", carrier="wind", p_set=p)
        n.add("Load", f"load{i}", bus=f"bus{i}", carrier="demand", p_set=p)
        n.generators_t.p[f"gen{i}"] = p
    write_network_record(n, path)
    return render_payload("sankey", {"threshold": 0.05}, [path], ["n"]).notes


def mass_note(notes: list[str]) -> str:
    return next(n for n in notes if n.startswith("mass carriers"))


def test_mass_note_lists_six_carriers_and_counts_the_rest(tmp_path: Path) -> None:
    side = [(f"co{i}", "t_co2") for i in range(8)]
    assert mass_note(side_buses_notes(tmp_path / "n.record", side)) == (
        "mass carriers left out, not energy: "
        "{bus_carrier:co0} (t_co2), {bus_carrier:co1} (t_co2), "
        "{bus_carrier:co2} (t_co2), {bus_carrier:co3} (t_co2), "
        "{bus_carrier:co4} (t_co2), {bus_carrier:co5} (t_co2) and 2 more"
    )


def test_mass_note_of_six_carriers_has_no_suffix(tmp_path: Path) -> None:
    side = [(f"co{i}", "t_co2") for i in range(6)]
    note = mass_note(side_buses_notes(tmp_path / "n.record", side))
    assert note.count("{bus_carrier:") == 6
    assert note.endswith("{bus_carrier:co5} (t_co2)")


def test_mass_note_cuts_the_carrier_and_the_unit(tmp_path: Path) -> None:
    side = [("c" * 80, "t_" + "u" * 80)]
    assert mass_note(side_buses_notes(tmp_path / "n.record", side)) == (
        "mass carriers left out, not energy: "
        f"{{bus_carrier:{'c' * 59}…}} (t_{'u' * 57}…)"
    )


@pytest.mark.parametrize(
    ("name", "quoted"), [("heat", "heat"), ("c" * 80, "c" * 59 + "…")]
)
def test_small_carrier_note_cuts_a_long_name_only(
    tmp_path: Path, name: str, quoted: str
) -> None:
    notes = side_buses_notes(tmp_path / "n.record", [(name, "MWh")])
    assert (
        "1 small carrier, each under 5% of the largest, folded into their "
        f"neighbours' other: {{bus_carrier:{quoted}}}"
    ) in notes


def test_a_graph_over_the_edge_cap_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    record = sankey_unit_record(tmp_path / "n.record", "MWh", with_load=True)
    monkeypatch.setattr(sankey_source, "MAX_SANKEY_EDGES", 1)
    with pytest.raises(UnprocessableError, match=r"edges.*limit|limit.*edges") as err:
        render_payload("sankey", {"threshold": 0}, [record], ["n"])
    assert "1" in str(err.value)
    assert "threshold" in str(err.value)


def test_a_graph_over_the_node_cap_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    record = sankey_unit_record(tmp_path / "n.record", "MWh")
    monkeypatch.setattr(sankey_source, "MAX_SANKEY_NODES", 1)
    with pytest.raises(UnprocessableError, match="nodes"):
        render_payload("sankey", {}, [record], ["n"])
