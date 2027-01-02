"""The `emissions` metric: the atmosphere path, the factor path and the notes."""

from __future__ import annotations

from itertools import pairwise
from typing import TYPE_CHECKING

import pandas as pd
import pypsa
import pytest

from recordstats import StatisticsQuery
from recordstats.cache import open_record
from recordstats.query import COMPONENTS
from tests.recordstats.fixtures import FixtureStore, group_of
from tests.recordstats.networks import exportable, write_record_dir
from tests.recordstats.oracle import parity_failure

if TYPE_CHECKING:
    from pathlib import Path

    from recordstats import StatisticsFrame

ATMOSPHERE_NOTE = "emissions: CO₂ balance of bus carrier 'co2'"
FACTOR_NOTE = (
    "emissions: carrier emission factors \u00d7 generator primary energy, plus "
    "\u00d7 net energy drawn from stores and storage units"
)
NEITHER_NOTE = "emissions: no CO₂ bus and no emission factors"


def _emissions(store: FixtureStore, name: str, **options: object) -> StatisticsFrame:
    fixture = store.get(name)
    query = StatisticsQuery(metric="emissions", networks=fixture.networks, **options)
    return store.compute(query, fixture)


@group_of("carbon_management")
def test_atmosphere_path_matches_the_co2_balance_without_stores(
    stats_fixtures: FixtureStore,
) -> None:
    ours = _emissions(stats_fixtures, "carbon_management")
    fixture = stats_fixtures.get("carbon_management")
    balance = StatisticsQuery(
        metric="energy_balance",
        networks=fixture.networks,
        groupby=["carrier"],
        filters={
            "bus_carrier": "co2",
            "components": [c for c in COMPONENTS if c not in {"Store", "StorageUnit"}],
        },
    )
    expected = stats_fixtures.oracle(balance, fixture)
    assert parity_failure(ours, expected) is None
    values = ours.frame.set_index("carrier")["value"]
    assert values["DAC"] < 0
    assert (values > 0).any()
    assert ours.unit == "t_co2"
    assert ours.notes == (ATMOSPHERE_NOTE,)


@group_of("ac_dc_meshed")
def test_factor_path_is_weighted_primary_energy_times_the_factor(
    stats_fixtures: FixtureStore,
) -> None:
    ours = _emissions(stats_fixtures, "ac_dc_meshed")
    n = stats_fixtures.get("ac_dc_meshed").members[0].network
    gas = n.generators.index[n.generators["carrier"] == "gas"]
    weights = n.snapshot_weightings["generators"]
    primary = n.generators_t.p[gas].div(n.generators.loc[gas, "efficiency"])
    expected = float(primary.mul(weights, axis=0).sum().sum()) * 0.24
    assert expected > 0
    values = ours.frame.set_index("carrier")["value"]
    assert values["gas"] == pytest.approx(expected)
    assert set(values.index) <= {"gas"} | set(
        n.carriers.index[n.carriers["co2_emissions"] != 0]
    )
    assert ours.notes == (FACTOR_NOTE,)


@group_of("model_energy")
def test_neither_path_gives_an_empty_frame_with_the_note(
    stats_fixtures: FixtureStore,
) -> None:
    ours = _emissions(stats_fixtures, "model_energy")
    assert ours.frame.empty
    assert ours.notes == (NEITHER_NOTE,)


@group_of("ac_dc_meshed")
def test_the_factor_path_honours_the_time_step(stats_fixtures: FixtureStore) -> None:
    whole = _emissions(stats_fixtures, "ac_dc_meshed")
    by_step = _emissions(stats_fixtures, "ac_dc_meshed", groupby_time="none")
    assert "snapshot" in by_step.frame.columns
    total = by_step.frame.groupby("carrier")["value"].sum()
    assert total["gas"] == pytest.approx(
        whole.frame.set_index("carrier")["value"]["gas"]
    )
    assert by_step.notes == whole.notes


@group_of("dynamic_generator_efficiency")
def test_the_factor_path_uses_a_time_varying_generator_efficiency(
    stats_fixtures: FixtureStore,
) -> None:
    ours = _emissions(stats_fixtures, "dynamic_generator_efficiency")
    n = stats_fixtures.get("dynamic_generator_efficiency").members[0].network
    efficiency = n.generators_t.efficiency["gen"]
    weights = n.snapshot_weightings["generators"]
    expected = float((n.generators_t.p["gen"] * weights / efficiency).sum()) * 0.2
    assert expected > 0
    values = ours.frame.set_index("carrier")["value"]
    assert values["gas"] == pytest.approx(expected)


GAS_FACTOR = 0.2
PERIODS = [2030, 2040]


def _fuel_network(
    snapshots: pd.Index, demand: list[float], *, generator: bool = False
) -> pypsa.Network:
    """One bus with a dear clean backup, and a fossil generator when asked for.

    The weights for energy, storage and cost all differ from each other and from 1.
    """
    n = pypsa.Network()
    n.set_snapshots(snapshots)
    if isinstance(snapshots, pd.MultiIndex):
        n.investment_periods = PERIODS
    ranks = range(len(snapshots))
    n.snapshot_weightings["objective"] = 7.0
    n.snapshot_weightings["generators"] = [2.0 + i for i in ranks]
    n.snapshot_weightings["stores"] = [1.0 + 0.5 * (i % 2) for i in ranks]
    n.add("Carrier", ["AC", "backup", "gas"], co2_emissions=[0.0, 0.0, GAS_FACTOR])
    n.add("Bus", "bus", carrier="AC")
    n.add("Load", "load", bus="bus", p_set=demand)
    n.add(
        "Generator", "backup", bus="bus", carrier="backup", p_nom=1e3, marginal_cost=99
    )
    if generator:
        n.add(
            "Generator",
            "turbine",
            bus="bus",
            carrier="gas",
            p_nom=3.0,
            efficiency=0.5,
            marginal_cost=0.5,
        )
    return n


def _add_store(n: pypsa.Network, name: str = "store", **options: object) -> None:
    given = {"e_nom": 100.0, "e_initial": 80.0, "marginal_cost": 1.0, **options}
    n.add("Store", name, bus="bus", carrier="gas", **given)


def _add_unit(n: pypsa.Network, **options: object) -> None:
    given = {
        "p_nom": 50.0,
        "max_hours": 2.0,
        "state_of_charge_initial": 40.0,
        "marginal_cost": 1.0,
        **options,
    }
    n.add("StorageUnit", "unit", bus="bus", carrier="gas", **given)


def _hours(count: int) -> pd.DatetimeIndex:
    return pd.date_range("2024-01-01", periods=count, freq="h")


def _period_hours(count: int) -> pd.MultiIndex:
    return pd.MultiIndex.from_product(
        [PERIODS, _hours(count)], names=["period", "timestep"]
    )


def _limited(n: pypsa.Network, *, initial: float = 0.0) -> float:
    """Solve `n` under a CO2 limit that does not bind, and return its left side.

    The solved constraint keeps the `initial` levels on its right side.
    """
    n.add(
        "GlobalConstraint",
        "co2",
        type="primary_energy",
        carrier_attribute="co2_emissions",
        sense="<=",
        constant=1e6,
    )
    status, condition = n.optimize(
        solver_name="highs", multi_investment_periods=n.has_investment_periods
    )
    assert (status, condition) == ("ok", "optimal")
    left = n.model.constraints["GlobalConstraint-co2"].lhs.solution
    return float(left.sum()) + GAS_FACTOR * initial


def _recorded(n: pypsa.Network, path: Path, **options: object) -> pd.DataFrame:
    """The emissions of `n` written as a record under `path`."""
    record = path / "record"
    if not record.exists():
        write_record_dir(exportable(n), record)
    query = StatisticsQuery(metric="emissions", networks=["n"], **options)
    with open_record(record) as reader:
        return reader.statistics(query).frame


def _total(frame: pd.DataFrame) -> float:
    return float(frame["value"].sum())


@pytest.mark.parametrize("generator", [False, True], ids=["alone", "generator"])
@pytest.mark.parametrize("storage", ["Store", "StorageUnit"])
def test_fuel_from_storage_counts_as_in_the_co2_limit(
    tmp_path: Path, storage: str, *, generator: bool
) -> None:
    n = _fuel_network(_hours(4), [8.0, 5.0, 9.0, 4.0], generator=generator)
    if storage == "Store":
        _add_store(n)
    else:
        _add_unit(n)
    left = _limited(n, initial=80.0 if storage == "Store" else 40.0)
    assert left > 0
    frame = _recorded(n, tmp_path, groupby=["name"])
    assert _total(frame) == pytest.approx(left)
    assert set(frame["component"]) == {storage} | (
        {"Generator"} if generator else set()
    )


def _drawn(n: pypsa.Network, name: str = "store") -> pd.Series:
    """The CO2 of what the store dispatched per snapshot, read off its power."""
    weights = n.snapshot_weightings["stores"]
    return n.stores_t.p[name] * weights * GAS_FACTOR


def test_a_store_drained_at_once_counts_whole_even_after_netcdf(tmp_path: Path) -> None:
    # The export drops a level that is 0 throughout.
    n = _fuel_network(_hours(3), [100.0, 0.0, 0.0])
    n.snapshot_weightings["stores"] = 1.0
    _add_store(n)
    _limited(n)
    path = tmp_path / "n.nc"
    exportable(n).export_to_netcdf(path)
    again = pypsa.Network(path)
    assert again.stores_t.e.empty

    for network, folder in ((n, "direct"), (again, "netcdf")):
        (tmp_path / folder).mkdir()
        assert _total(_recorded(network, tmp_path / folder)) == pytest.approx(16.0)


def test_an_unsolved_store_adds_nothing(tmp_path: Path) -> None:
    n = _fuel_network(_hours(3), [1.0, 1.0, 1.0])
    _add_store(n)
    assert _recorded(n, tmp_path).empty


def test_a_filled_store_has_negative_emissions(tmp_path: Path) -> None:
    n = _fuel_network(_hours(3), [1.0, 1.0, 1.0])
    # Being paid more per MWh taken in than the backup costs, it fills up.
    _add_store(n, e_initial=0.0, e_nom=10.0, marginal_cost=200.0)
    _limited(n)
    assert _total(_recorded(n, tmp_path)) == pytest.approx(-2.0)


@pytest.mark.parametrize("options", [{}, {"step": "snapshot"}], ids=["whole", "step"])
def test_a_cyclic_store_adds_nothing(
    tmp_path: Path, options: dict[str, object]
) -> None:
    n = _fuel_network(_hours(4), [20.0, 1.0, 20.0, 1.0], generator=True)
    _add_store(n, e_cyclic=True)
    left = _limited(n)
    level = n.stores_t.e["store"]
    assert level.max() > level.min()
    frame = _recorded(n, tmp_path, groupby=["name"], **options)
    assert set(frame["name"]) == {"turbine"}
    assert _total(frame) == pytest.approx(left)


def test_each_month_shows_its_own_fall(tmp_path: Path) -> None:
    n = _fuel_network(pd.date_range("2024-01-30", periods=4, freq="D"), [5, 3, 7, 4])
    _add_store(n)
    left = _limited(n, initial=80.0)
    frame = _recorded(n, tmp_path, step="M")
    drawn = _drawn(n)
    expected = [drawn.iloc[:2].sum(), drawn.iloc[2:].sum()]
    assert min(expected) > 0
    assert frame.sort_values("step")["value"].tolist() == pytest.approx(expected)
    assert _total(frame) == pytest.approx(left)


def test_a_late_window_counts_only_its_own_steps(tmp_path: Path) -> None:
    n = _fuel_network(_hours(4), [5.0, 3.0, 7.0, 4.0])
    _add_store(n)
    _limited(n)
    window = {"start": n.snapshots[2].isoformat()}
    frame = _recorded(n, tmp_path, window=window)
    assert _total(frame) == pytest.approx(_drawn(n).iloc[2:].sum())


def test_periods_that_start_anew_count_each_for_itself(tmp_path: Path) -> None:
    n = _fuel_network(_period_hours(3), [5, 3, 7, 4, 9, 2])
    n.investment_period_weightings["years"] = [10.0, 5.0]
    _add_store(n, e_initial_per_period=True)
    left = _limited(n, initial=80.0 * 15)
    got = _recorded(n, tmp_path).set_index("period")["value"]
    assert got.to_dict() == pytest.approx(
        _drawn(n).groupby(level="period").sum().to_dict()
    )
    assert (got * n.investment_period_weightings["years"]).sum() == pytest.approx(left)


@pytest.mark.parametrize("storage", ["Store", "StorageUnit"])
def test_a_level_carried_over_the_periods_counts_once(
    tmp_path: Path, storage: str
) -> None:
    n = _fuel_network(_period_hours(3), [5, 3, 7, 4, 9, 2])
    n.investment_period_weightings["years"] = 1.0
    if storage == "Store":
        _add_store(n)
    else:
        _add_unit(n)
    left = _limited(n, initial=80.0 if storage == "Store" else 40.0)
    frame = _recorded(n, tmp_path)
    assert (frame["value"] > 0).tolist() == [True, True]
    assert _total(frame) == pytest.approx(left)


def test_only_active_periods_of_a_store_count(tmp_path: Path) -> None:
    n = _fuel_network(_period_hours(2), [5.0, 3.0, 7.0, 4.0])
    _add_store(n, "retired", build_year=2030, lifetime=10)
    _add_store(n, "late", build_year=2040, lifetime=10)
    _limited(n)
    frame = _recorded(n, tmp_path, groupby=["name"])
    got = frame.set_index(["name", "period"])["value"].to_dict()
    assert got == pytest.approx(
        {
            ("retired", 2030): _drawn(n, "retired").loc[2030].sum(),
            ("late", 2040): _drawn(n, "late").loc[2040].sum(),
        }
    )
    assert min(got.values()) > 0


@pytest.mark.parametrize("periods", [True, False], ids=["periods", "one period"])
def test_cycling_per_period_counts_only_without_periods(
    tmp_path: Path, *, periods: bool
) -> None:
    n = _fuel_network(_period_hours(2) if periods else _hours(4), [20, 1, 20, 1])
    _add_store(n, e_cyclic_per_period=True)
    n.optimize(solver_name="highs", multi_investment_periods=periods)
    total = _total(_recorded(n, tmp_path))
    # pypsa ignores the flag of a network without periods.
    assert total == pytest.approx(0.0 if periods else _drawn(n).sum())
    assert periods or total > 0


def test_mean_and_single_snapshots_are_rates_over_the_energy_weights(
    tmp_path: Path,
) -> None:
    n = _fuel_network(_hours(4), [8.0, 5.0, 9.0, 4.0], generator=True)
    _add_store(n)
    left = _limited(n, initial=80.0)
    weights = n.snapshot_weightings["generators"]

    mean = _recorded(n, tmp_path, groupby_time="mean")
    assert _total(mean) * weights.sum() == pytest.approx(left)
    single = _recorded(n, tmp_path, groupby_time="none").set_index("snapshot")["value"]
    assert (single * weights).sum() == pytest.approx(left)
    steps = _recorded(n, tmp_path, groupby_time="mean", step="snapshot")
    assert steps["value"].tolist() == pytest.approx(single.tolist())


def _add_lossy(n: pypsa.Network, storage: str) -> None:
    """Add a storage asset whose losses, and inflow, move its level as well."""
    if storage == "Store":
        _add_store(n, standing_loss=0.05)
    else:
        _add_unit(
            n,
            state_of_charge_initial=80.0,
            standing_loss=0.05,
            efficiency_store=0.9,
            efficiency_dispatch=[0.8, 0.5, 0.8, 0.5],
            inflow=[1.0, 2.0, 3.0, 4.0],
        )


def _levels(n: pypsa.Network, storage: str) -> list[float]:
    if storage == "Store":
        return n.stores_t.e["store"].tolist()
    return n.storage_units_t.state_of_charge["unit"].tolist()


@pytest.mark.parametrize("storage", ["Store", "StorageUnit"])
def test_a_rolling_horizon_counts_from_the_first_level(
    tmp_path: Path, storage: str
) -> None:
    n = _fuel_network(_hours(4), [4.0, 3.0, 5.0, 2.0])
    _add_lossy(n, storage)
    n.optimize.optimize_with_rolling_horizon(horizon=2, solver_name="highs")
    levels = _levels(n, storage)
    # pypsa overwrote the initial level with the last window's.
    initial = (
        n.stores.e_initial["store"]
        if storage == "Store"
        else n.storage_units.state_of_charge_initial["unit"]
    )
    assert initial == pytest.approx(levels[1])
    steps = _recorded(n, tmp_path, step="snapshot")["value"]
    falls = [a - b for a, b in pairwise([80.0, *levels])]
    assert steps.tolist() == pytest.approx([GAS_FACTOR * fall for fall in falls])


@pytest.mark.parametrize("solved", [slice(0, 2), slice(2, 4)], ids=["head", "tail"])
@pytest.mark.parametrize("storage", ["Store", "StorageUnit"])
def test_snapshots_outside_the_solve_count_nothing(
    tmp_path: Path, storage: str, solved: slice
) -> None:
    n = _fuel_network(_hours(4), [4.0, 3.0, 5.0, 2.0])
    _add_lossy(n, storage)
    n.optimize(n.snapshots[solved], solver_name="highs")
    levels = _levels(n, storage)[solved]
    assert min(levels) > 0
    steps = _recorded(n, tmp_path, step="snapshot")["value"]
    falls = [a - b for a, b in pairwise([80.0, *levels])]
    # A step of 0 has no row.
    assert steps.tolist() == pytest.approx([GAS_FACTOR * fall for fall in falls])


def test_each_scenario_has_its_own_fall(tmp_path: Path) -> None:
    n = _fuel_network(_hours(3), [5.0, 3.0, 7.0])
    _add_store(n)
    n.set_scenarios({"low": 0.5, "high": 0.5})
    n.loads_t.p_set[("high", "load")] = [10.0, 6.0, 14.0]
    n.stores.loc[("high", "store"), "e_initial"] = 90.0
    _, condition = n.optimize(solver_name="highs")
    assert condition == "optimal"
    got = _recorded(n, tmp_path).set_index("scenario")["value"].to_dict()
    weights = n.snapshot_weightings["stores"]
    expected = {
        s: float((n.stores_t.p[(s, "store")] * weights).sum()) * GAS_FACTOR
        for s in ("low", "high")
    }
    assert expected["low"] != pytest.approx(expected["high"])
    assert got == pytest.approx(expected)


def test_a_store_query_keeps_the_storage_units_for_the_next_one(
    tmp_path: Path,
) -> None:
    n = _fuel_network(_hours(3), [5.0, 3.0, 7.0])
    _add_store(n, e_initial=4.0)
    _add_unit(n)
    left = _limited(n, initial=44.0)
    write_record_dir(exportable(n), tmp_path / "record")
    with open_record(tmp_path / "record") as reader:
        totals = [
            _total(
                reader.statistics(
                    StatisticsQuery(
                        metric="emissions",
                        networks=["n"],
                        filters={"components": [component]},
                    )
                ).frame
            )
            for component in ("Store", "StorageUnit")
        ]
    assert all(totals)
    assert sum(totals) == pytest.approx(left)
