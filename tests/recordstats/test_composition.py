"""The composition reads of `RecordReader`, over the parity fixture store."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pandas as pd
import pypsa
import pytest

from recordstats import StatisticsQuery, atmosphere_carrier, is_mass_unit
from recordstats.cache import open_record
from recordstats.composition import BusCarrierSummary, _loads, bus_carrier_summaries
from tests.recordstats.fixtures import FixtureStore, group_of
from tests.recordstats.networks import (
    exportable,
    solved,
    timed_network,
    write_record_dir,
)

if TYPE_CHECKING:
    from pathlib import Path

    from recordstats.reader import RecordReader


def _reader(store: FixtureStore, name: str) -> RecordReader:
    return store.reader(store.get(name).members[0])


@pytest.mark.parametrize(
    ("unit", "expected"),
    [
        ("t_co2", True),
        ("kt", True),
        ("Mt", True),
        (" Mt ", True),
        ("MWh_th", False),
        ("MWh", False),
        ("", False),
        (None, False),
    ],
)
def test_is_mass_unit(unit: str | None, expected: object) -> None:
    assert is_mass_unit(unit) is expected


def _summary(name: str, *, mass: bool = True) -> BusCarrierSummary:
    return BusCarrierSummary(name, "t" if mass else "MWh", mass, 1, (), 0.0)


def test_atmosphere_prefers_exact_then_atmosphere_then_shortest() -> None:
    assert atmosphere_carrier([_summary("co2 stored"), _summary("co2")]) == "co2"
    assert (
        atmosphere_carrier([_summary("co2 stored"), _summary("co2 atmosphere")])
        == "co2 atmosphere"
    )
    assert atmosphere_carrier([_summary("co2 zz"), _summary("co2 ab")]) == "co2 ab"
    assert atmosphere_carrier([_summary("CO2 stored"), _summary("CO2 s")]) == "CO2 s"
    assert atmosphere_carrier([_summary("co2", mass=False)]) is None
    assert atmosphere_carrier([_summary("methane")]) is None
    assert atmosphere_carrier([]) is None


@group_of("ac_dc_meshed")
def test_ac_dc_meshed_facts(stats_fixtures: FixtureStore) -> None:
    reader = _reader(stats_fixtures, "ac_dc_meshed")
    by_name = {s.name: s for s in reader.bus_carrier_summaries()}
    assert set(by_name) == {"AC", "DC"}
    assert by_name["AC"].bus_count == len(
        stats_fixtures.get("ac_dc_meshed")
        .members[0]
        .network.buses.query("carrier == 'AC'")
    )
    assert by_name["DC"].bus_count > 0
    assert not by_name["AC"].mass
    assert by_name["AC"].load > 0
    assert by_name["AC"].carriers == tuple(sorted(by_name["AC"].carriers))
    assert reader.emission_factors() == {"gas": 0.24}
    assert reader.co2_limit() == 1000
    assert reader.component_counts()["Bus"] == sum(
        s.bus_count for s in by_name.values()
    )


@group_of("ac_dc_meshed")
def test_load_matches_the_network(stats_fixtures: FixtureStore) -> None:
    fixture = stats_fixtures.get("ac_dc_meshed")
    n = fixture.members[0].network
    weights = n.snapshot_weightings["generators"]
    expected = float((n.c.loads.dynamic.p.mul(weights, axis=0)).sum().sum())
    total = sum(
        s.load for s in _reader(stats_fixtures, "ac_dc_meshed").bus_carrier_summaries()
    )
    assert total == pytest.approx(expected)


@group_of("carbon_management")
def test_carbon_management_mass_carriers(stats_fixtures: FixtureStore) -> None:
    reader = _reader(stats_fixtures, "carbon_management")
    summaries = reader.bus_carrier_summaries()
    mass = {s.name for s in summaries if s.mass}
    assert {"co2", "co2 stored", "co2 sequestered"} <= mass
    assert atmosphere_carrier(summaries) == "co2"
    stores = reader.asset_carriers("Store")
    energy = reader.asset_carriers("Store", energy_only=True)
    assert set(energy) < set(stores)
    assert energy == tuple(sorted(energy))
    n = stats_fixtures.get("carbon_management").members[0].network
    mass_buses = set(n.buses.index[n.buses["unit"].map(is_mass_unit)])
    on_mass = set(n.stores.loc[n.stores["bus"].isin(mass_buses), "carrier"])
    assert on_mass
    assert not on_mass - set(stores)
    assert on_mass.isdisjoint(
        set(energy) - set(n.stores.loc[~n.stores["bus"].isin(mass_buses), "carrier"])
    )


@group_of("multi_period")
def test_multi_period_snapshot_summary(stats_fixtures: FixtureStore) -> None:
    fixture = stats_fixtures.get("multi_period")
    n = fixture.members[0].network
    summary = _reader(stats_fixtures, "multi_period").snapshot_summary()
    first = n.snapshots.get_level_values("period").unique()[0]
    stamps = pd.DatetimeIndex(
        n.snapshots.get_level_values("timestep")[
            n.snapshots.get_level_values("period") == first
        ]
    )
    assert summary.count == len(n.snapshots)
    assert summary.step == stamps.to_series().diff().dropna().median()
    assert summary.weighted_hours == pytest.approx(
        float(n.snapshot_weightings["generators"].sum())
    )
    assert summary.start is not None
    assert summary.end is not None
    assert summary.horizon == stamps.max() - stamps.min() + summary.step


@group_of("scigrid_de")
def test_no_country_column_gives_no_countries(stats_fixtures: FixtureStore) -> None:
    reader = _reader(stats_fixtures, "scigrid_de")
    assert "country" not in reader.static_columns("Bus")
    assert reader.countries() == ()


@group_of("ac_dc_meshed")
def test_countries_are_the_sorted_bus_countries(stats_fixtures: FixtureStore) -> None:
    n = stats_fixtures.get("ac_dc_meshed").members[0].network
    countries = _reader(stats_fixtures, "ac_dc_meshed").countries()
    assert countries == tuple(sorted(set(n.buses["country"].dropna()) - {""}))
    assert countries


def test_bus_units_mixed_and_missing(tmp_path: Path) -> None:
    n = timed_network()
    n.add("Carrier", ["AC", "gas"])
    n.add("Bus", ["a", "b"], carrier="AC", unit=["MWh", ""])
    n.add("Bus", "c", carrier="gas", unit="")
    write_record_dir(n, tmp_path / "record")
    with open_record(tmp_path / "record") as reader:
        summaries = {s.name: s for s in bus_carrier_summaries(reader)}
    assert summaries["AC"].unit == "MWh"
    assert summaries["gas"].unit is None


def _load_by_bus(n: pypsa.Network, tmp_path: Path) -> dict[str, float]:
    write_record_dir(n, tmp_path / "record")
    with open_record(tmp_path / "record") as reader:
        loads = _loads(reader)
    return dict(zip(loads["bus"], loads["load"], strict=True))


def _load_network(*, periods: bool) -> pypsa.Network:
    n = pypsa.Network()
    if periods:
        n.set_snapshots(
            pd.MultiIndex.from_product(
                [[2030, 2040], pd.date_range("2024-01-01", periods=3, freq="h")]
            )
        )
        n.investment_periods = [2030, 2040]
        n.snapshot_weightings["generators"] = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]
    else:
        n.set_snapshots(pd.date_range("2024-01-01", periods=3, freq="h"))
        n.snapshot_weightings["generators"] = [1.0, 2.0, 3.0]
    n.snapshot_weightings["objective"] = 52.0
    n.add("Bus", ["a", "b", "c", "d"])
    n.add("Load", "static", bus="a", p_set=10.0)
    n.add("Load", "varying", bus="b", p_set=0.0)
    n.add("Load", "mixed_zero", bus="c", p_set=5.0)
    n.add("Load", "second_on_a", bus="a", p_set=1.0)
    n.add("Load", "no_p_set", bus="d")
    n.loads_t.p_set["varying"] = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0][: len(n.snapshots)]
    return n


@pytest.mark.parametrize("periods", [False, True])
def test_load_totals_by_bus(tmp_path: Path, *, periods: bool) -> None:
    totals = _load_by_bus(_load_network(periods=periods), tmp_path)
    weight_sum = 21.0 if periods else 6.0
    varying = 91.0 if periods else 14.0  # sum(value * weight)
    assert totals["a"] == pytest.approx(11.0 * weight_sum)
    assert totals["b"] == pytest.approx(varying)
    assert totals["c"] == pytest.approx(5.0 * weight_sum)
    assert totals["d"] == pytest.approx(0.0)


def _costly_week() -> pypsa.Network:
    """40 MWh of load in snapshots that count 52 times in the cost only."""
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=4, freq="h"))
    n.snapshot_weightings["objective"] = 52.0
    n.add("Carrier", ["AC", "demand"])
    n.add("Bus", "bus", carrier="AC")
    n.add("Generator", "gen", bus="bus", carrier="AC", p_nom=50.0, marginal_cost=1.0)
    n.add("Load", "load", bus="bus", carrier="demand", p_set=[5.0, 15.0, 10.0, 10.0])
    return n


@pytest.mark.parametrize("solve", [False, True], ids=["unsolved", "solved"])
def test_the_described_load_and_hours_are_weighted_for_energy(
    tmp_path: Path, *, solve: bool
) -> None:
    n = _costly_week()
    if solve:
        n = exportable(solved(n))
    write_record_dir(n, tmp_path / "record")
    with open_record(tmp_path / "record") as reader:
        (summary,) = reader.bus_carrier_summaries()
        hours = reader.snapshot_summary().weighted_hours
        withdrawn = reader.statistics(
            StatisticsQuery(
                metric="withdrawal",
                networks=["n"],
                filters={"components": ["Load"]},
            )
        ).frame["value"]

    assert summary.load == pytest.approx(40.0)
    assert hours == pytest.approx(4.0)
    if solve:
        assert summary.load == pytest.approx(withdrawn.sum())
