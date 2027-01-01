"""Engine behaviour beyond parity: frame shape, units, refusals, retirement."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pandas as pd
import pypsa
import pytest

from recordstats.engine import (
    METRICS,
    MetricSpec,
    compute_statistics,
)
from recordstats.errors import StatisticsQueryError
from recordstats.query import StatisticsQuery
from tests.recordstats.fixtures import group_of
from tests.recordstats.networks import solved, write_record_dir

if TYPE_CHECKING:
    from pathlib import Path

    from recordstats.query import StatisticsFrame
    from recordstats.reader import RecordReader
    from tests.recordstats.fixtures import Fixture, FixtureStore


@pytest.fixture
def meshed_reader(stats_fixtures: FixtureStore) -> tuple[Fixture, RecordReader]:
    """The meshed example and a reader on its first member."""
    f = stats_fixtures.get("ac_dc_meshed")
    return f, stats_fixtures.reader(f.members[0])


def run(
    store: FixtureStore,
    fixture: str,
    metric: str = "installed_capacity",
    **options: Any,
) -> StatisticsFrame:
    f = store.get(fixture)
    query = StatisticsQuery(metric=metric, networks=f.networks, **options)
    return compute_statistics(query, f.records)


@group_of("ac_dc_meshed")
def test_unregistered_metric_fails_naming_it(
    stats_fixtures: FixtureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Unregister one metric to reach the unregistered-metric refusal.
    monkeypatch.delitem(METRICS, "revenue")
    f = stats_fixtures.get("ac_dc_meshed")
    query = StatisticsQuery(metric="revenue", networks=f.networks)
    with pytest.raises(NotImplementedError, match="revenue"):
        compute_statistics(query, f.records)


@group_of("ac_dc_meshed")
def test_records_must_align_with_networks(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("ac_dc_meshed")
    query = StatisticsQuery(
        metric="installed_capacity", networks=[*f.networks, "another"]
    )
    with pytest.raises(ValueError, match="aligned"):
        compute_statistics(query, f.records)


@group_of("ac_dc_meshed")
def test_plain_frame_shape(stats_fixtures: FixtureStore) -> None:
    result = run(stats_fixtures, "ac_dc_meshed")
    assert result.dimensions == ("component", "carrier")
    assert list(result.frame.columns) == ["component", "carrier", "value"]
    assert result.unit == "MW"
    assert (result.frame["value"] != 0).all()


@pytest.mark.parametrize(
    ("fixture", "options", "dimensions"),
    [
        pytest.param(fixture, options, dimensions, id=name, marks=group_of(fixture))
        for name, fixture, options, dimensions in [
            (
                "groupby-false",
                "ac_dc_meshed",
                {"groupby": False},
                ("component", "name"),
            ),
            (
                "groupby-list",
                "ac_dc_meshed",
                {"groupby": ["bus", "carrier"]},
                ("component", "bus", "carrier"),
            ),
            ("periods", "multi_period", {}, ("component", "period", "carrier")),
            (
                "scenarios",
                "stochastic_nominal",
                {},
                ("component", "scenario", "carrier"),
            ),
        ]
    ],
)
def test_the_frame_dimensions_follow_groupby_and_the_axes(
    stats_fixtures: FixtureStore,
    fixture: str,
    options: dict[str, Any],
    dimensions: tuple[str, ...],
) -> None:
    assert run(stats_fixtures, fixture, **options).dimensions == dimensions


@group_of("comparison")
def test_several_networks_lead_with_network(stats_fixtures: FixtureStore) -> None:
    f = stats_fixtures.get("comparison")
    both = run(stats_fixtures, "comparison", metric="optimal_capacity")
    assert both.dimensions == ("network", "component", "carrier")
    assert list(both.frame["network"].unique()) == f.networks
    for member in f.members:
        alone = compute_statistics(
            StatisticsQuery(metric="optimal_capacity", networks=[member.id]),
            [member.record],
        ).frame
        part = both.frame[both.frame["network"] == member.id].drop(columns="network")
        assert part.reset_index(drop=True).equals(alone.reset_index(drop=True))
    # The scaled copy needs different capacities, or the comparison proves nothing.
    totals = both.frame.groupby("network")["value"].sum()
    assert totals.iloc[0] != pytest.approx(totals.iloc[1])


@group_of("model_energy")
def test_drop_zero_is_optional(stats_fixtures: FixtureStore) -> None:
    kept = run(stats_fixtures, "model_energy", groupby=False, drop_zero=False)
    dropped = run(stats_fixtures, "model_energy", groupby=False)
    assert (kept.frame["value"] == 0).any()
    assert len(kept.frame) > len(dropped.frame)


@group_of("model_energy")
def test_units(stats_fixtures: FixtureStore) -> None:
    assert run(stats_fixtures, "model_energy").unit == "MW"
    assert run(stats_fixtures, "model_energy", "prices").unit == "currency / MWh"
    result = run(stats_fixtures, "model_energy", "optimal_capacity", storage=True)
    assert result.unit == "MWh"
    assert set(result.frame["component"]) <= {"Store", "StorageUnit"}


@group_of("model_energy")
def test_storage_overrides_the_requested_components(
    stats_fixtures: FixtureStore,
) -> None:
    result = run(
        stats_fixtures,
        "model_energy",
        "optimal_capacity",
        storage=True,
        filters={"components": ["Generator"]},
    )
    assert set(result.frame["component"]) == {"Store", "StorageUnit"}


@group_of("multi_period")
def test_storage_unit_counts_energy_through_max_hours(
    stats_fixtures: FixtureStore,
) -> None:
    f = stats_fixtures.get("multi_period")
    power = run(stats_fixtures, "multi_period", groupby=False)
    energy = run(stats_fixtures, "multi_period", groupby=False, storage=True)

    def pick(result: StatisticsFrame) -> pd.Series:
        rows = result.frame.query("name == 'batt_1'")
        return rows.set_index("period")["value"]

    assert f.members[0].network.c.storage_units.static.loc["batt_1", "max_hours"] == 4
    assert (pick(energy) == pytest.approx(4 * pick(power))).all()


@group_of("multi_period")
def test_assets_report_only_the_periods_they_are_active_in(
    stats_fixtures: FixtureStore,
) -> None:
    frame = run(stats_fixtures, "multi_period", groupby=False, drop_zero=False).frame
    periods = frame.groupby("name")["period"].apply(lambda s: sorted(s))
    assert periods["ccgt_old"] == [2030]  # built 2020, lifetime 12
    assert periods["peaker"] == [2030, 2035]  # built 2030, lifetime 10
    assert periods["wind_1"] == [2030, 2035, 2040]
    assert periods["electrolyser"] == [2030, 2035]  # built 2030, lifetime 8


@group_of("ac_dc_meshed")
def test_no_components_counts_nothing(stats_fixtures: FixtureStore) -> None:
    result = run(stats_fixtures, "ac_dc_meshed", filters={"components": []})
    assert result.frame.empty
    assert (
        METRICS["installed_capacity"].components(
            StatisticsQuery(
                metric="installed_capacity",
                networks=["n"],
                filters={"components": []},
            )
        )
        == ()
    )
    # The seam's default must read `[]` as none as well, for later metrics.
    base = METRICS["installed_capacity"]
    default = MetricSpec(
        name=base.name,
        default_groupby=base.default_groupby,
        compute=base.compute,
        unit=base.unit,
    ).components
    assert (
        default(
            StatisticsQuery(metric="supply", networks=["n"], filters={"components": []})
        )
        == ()
    )


@group_of("ac_dc_meshed")
@pytest.mark.parametrize("field", ["carrier", "bus_carrier"])
def test_a_regex_the_record_cannot_compile_is_refused(
    stats_fixtures: FixtureStore, field: str
) -> None:
    with pytest.raises(StatisticsQueryError, match=f"filters.{field}"):
        run(stats_fixtures, "ac_dc_meshed", filters={field: "(?=g)en"})


_NON_ADDITIVE = {"capacity_factor", "market_value", "prices"}
_NO_RESULTS = {"installed_capacity", "installed_capex"}
_SIGNED = {
    "energy_balance",
    "emissions",
    "transmission",
    "revenue",
    "market_value",
    "prices",
}


@pytest.mark.parametrize("metric", sorted(METRICS))
def test_metric_facts(metric: str) -> None:
    spec = METRICS[metric]
    assert spec.additive is (metric not in _NON_ADDITIVE)
    assert spec.requires_results is (metric not in _NO_RESULTS)
    assert spec.signed is (metric in _SIGNED)


@group_of("ac_dc_meshed")
@pytest.mark.parametrize(
    ("metric", "filters"),
    [
        ("installed_capacity", {}),
        ("energy_balance", {"bus_carrier": "AC"}),
        ("transmission", {}),
    ],
)
def test_statistics_unit_equals_the_frame_unit(
    meshed_reader: tuple[Fixture, RecordReader], metric: str, filters: dict[str, Any]
) -> None:
    f, reader = meshed_reader
    query = StatisticsQuery(metric=metric, networks=f.networks, filters=filters)
    assert reader.statistics_unit(query) == reader.statistics(query).unit


@group_of("ac_dc_meshed")
def test_statistics_unit_builds_no_ports(
    meshed_reader: tuple[Fixture, RecordReader], monkeypatch: pytest.MonkeyPatch
) -> None:
    f, reader = meshed_reader
    calls: list[object] = []
    monkeypatch.setattr(
        "recordstats.assets.prepare", lambda *a, **k: calls.append((a, k))
    )
    query = StatisticsQuery(metric="installed_capacity", networks=f.networks)
    reader.statistics_unit(query)
    assert calls == []


@group_of("ac_dc_meshed")
def test_statistics_unit_refuses_an_absent_bus_carrier(
    meshed_reader: tuple[Fixture, RecordReader],
) -> None:
    f, reader = meshed_reader
    query = StatisticsQuery(
        metric="energy_balance",
        networks=f.networks,
        filters={"bus_carrier": "nope"},
    )
    with pytest.raises(StatisticsQueryError):
        reader.statistics_unit(query)


def test_an_unlimited_asset_leaves_the_expansion_of_its_group(tmp_path: Path) -> None:
    n = pypsa.Network(snapshots=pd.date_range("2030-01-01", periods=1))
    n.add("Bus", "b", country="DE")
    n.add("Load", "l", bus="b", p_set=1)
    n.add("Generator", "g", bus="b", p_nom=2, marginal_cost=1)
    n.add("Store", "co2", bus="b", e_nom=float("inf"))
    n.add("Store", "H2", bus="b", e_nom=10, e_nom_extendable=True, e_nom_min=50)
    write_record_dir(solved(n), tmp_path / "n")
    query = StatisticsQuery(
        metric="expanded_capacity", networks=["n"], groupby=["country"], storage=True
    )
    frame = compute_statistics(query, [tmp_path / "n"]).frame
    assert list(frame["value"]) == [pytest.approx(40.0)]
