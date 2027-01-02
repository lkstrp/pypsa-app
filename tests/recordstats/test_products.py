"""The products of series an opened record keeps: costs, revenue and the rest."""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np
import pandas as pd
import pytest

from recordstats.sums import product_sums
from tests.recordstats.fixtures import BUILDERS
from tests.recordstats.networks import (
    dispatch_network,
    exportable,
    plain_network,
    solved,
    with_weightings,
    write_networks,
    write_record_dir,
)
from tests.support.record_queries import (
    RecordingReader,
    assert_close,
    assert_one_scan,
    statistics_frame,
    statistics_query,
    table_builds,
)

if TYPE_CHECKING:
    from pathlib import Path

    import pypsa

    from recordstats.cache import RecordCache

# The networks are solved and written once, in one worker.
pytestmark = pytest.mark.xdist_group("recordstats-products")

METRICS = (
    "opex",
    "system_cost",
    "revenue",
    "market_value",
    "emissions",
    "curtailment",
)
VARIANTS: tuple[dict[str, object], ...] = (
    {},
    {"groupby_time": "mean"},
    {"groupby": False},
    {"groupby": ["bus", "carrier"], "filters": {"at_port": "all"}},
    {"filters": {"components": ["Generator", "Link"]}},
    # A port named twice counts twice.
    {"filters": {"at_port": [1, 1]}},
    {"step": "snapshot"},
    {"step": "D"},
)
WINDOW = {"start": "2024-01-01T01:00:00", "end": "2024-01-01T04:00:00"}


def _costed() -> pypsa.Network:
    """A solved network with every kind of cost, some constant and some varying."""
    n = with_weightings(dispatch_network())
    n.add("Generator", "gas1", bus="a0", carrier="AC", p_nom=50.0, marginal_cost=7.0)
    n.add("Generator", "quad1", bus="a1", carrier="solar", p_nom=5.0)
    n.add("Generator", "piece1", bus="a2", carrier="solar", p_nom=5.0)
    n = solved(n)
    index = n.snapshots
    ranks = np.arange(len(index), dtype=float)
    n.generators_t.p["wind1"] = 1.0 + ranks / 3
    n.generators_t.p["gas1"] = 2.0 + ranks / 7
    n.generators_t.p["quad1"] = 0.5 + ranks / 11
    n.generators_t.p["piece1"] = 0.25 + ranks / 13
    n.generators_t.marginal_cost = pd.DataFrame({"gas1": 3.0 + ranks}, index=index)
    n.generators.loc["quad1", "marginal_cost_quadratic"] = 0.5
    n.generators_t.marginal_cost_piecewise_opt = pd.DataFrame(
        {"piece1": ranks / 5}, index=index
    )
    n.generators.loc["wind1", "committable"] = True
    n.generators.loc["wind1", ["start_up_cost", "stand_by_cost"]] = [4.0, 2.0]
    n.generators_t.start_up = pd.DataFrame({"wind1": ranks % 2}, index=index)
    n.generators_t.status = pd.DataFrame({"wind1": 1.0 - ranks % 2}, index=index)
    n.links.loc["electro1", "marginal_cost"] = 1.5
    n.links_t.marginal_cost = pd.DataFrame({"dc1": ranks / 2}, index=index)
    n.storage_units.loc["batt1", "marginal_cost_storage"] = 0.25
    n.stores_t.marginal_cost_storage = pd.DataFrame(
        {"store1": 1.0 + ranks}, index=index
    )
    n.carriers.loc["AC", "co2_emissions"] = 0.2
    n.carriers.loc["wind", "co2_emissions"] = 0.1
    n.carriers.loc["hydrogen storage", "co2_emissions"] = 0.3
    n.stores.loc["store1", "e_initial"] = 6.0
    n.stores_t.e["store1"] = 5.0 - ranks / 3
    falls = -n.stores_t.e["store1"].diff().fillna(-1.0)
    n.stores_t.p["store1"] = falls / n.snapshot_weightings["stores"]
    n.generators.loc["wind1", "efficiency"] = 0.8
    n.generators_t.efficiency = pd.DataFrame({"gas1": 0.4 + ranks / 20}, index=index)
    n.generators_t.p_max_pu = pd.DataFrame({"wind1": 0.5 + ranks / 20}, index=index)
    n.links_t.p_max_pu = pd.DataFrame({"dc1": 0.5 + ranks / 20}, index=index)
    n.links_t.p["dc1"] = 1.0 + ranks / 3
    return n


NETWORKS = {
    "costed": _costed,
    "multi_period": BUILDERS["multi_period"],
    "stochastic": BUILDERS["stochastic_costs"],
}


@pytest.fixture(scope="module")
def records(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    return write_networks(NETWORKS, tmp_path_factory.mktemp("products"))


@pytest.mark.parametrize("network", list(NETWORKS))
@pytest.mark.parametrize("metric", METRICS)
def test_kept_products_answer_as_one_scan_does(
    cache: RecordCache,
    scanning: RecordCache,
    records: dict[str, Path],
    network: str,
    metric: str,
) -> None:
    for options in VARIANTS:
        query = statistics_query(metric, **options)
        assert_close(
            statistics_frame(cache, records[network], query),
            statistics_frame(scanning, records[network], query),
        )
    assert table_builds(scanning, records[network], "product_") == {}
    # Only `costed` has emission factors.
    if metric != "emissions" or network == "costed":
        assert table_builds(cache, records[network], "product_")


def _expected_opex(n: pypsa.Network) -> pd.Series:
    """Objective-weighted cost of the generators of `_costed`, by name."""
    weights = n.snapshot_weightings["objective"]
    p = n.generators_t.p
    costs = {
        "wind1": p["wind1"] * 1.0 + n.generators_t.status["wind1"] * 2.0,
        "gas1": p["gas1"] * n.generators_t.marginal_cost["gas1"],
        "quad1": p["quad1"] ** 2 * 0.5,
        "piece1": p["piece1"] * n.generators_t.marginal_cost_piecewise_opt["piece1"],
    }
    expected = {name: (cost * weights).sum() for name, cost in costs.items()}
    # A start-up weighs 1 however the snapshot is weighted.
    expected["wind1"] += 4.0 * n.generators_t.start_up["wind1"].sum()
    return pd.Series(expected)


@pytest.mark.parametrize("options", [{}, {"step": "D"}], ids=["kept", "scan"])
def test_opex_prices_constant_varying_quadratic_piecewise_and_committed(
    cache: RecordCache, tmp_path: Path, options: dict[str, object]
) -> None:
    network = _costed()
    write_record_dir(exportable(network), tmp_path / "net")
    query = statistics_query(
        "opex", groupby=["name"], filters={"components": ["Generator"]}, **options
    )

    got = statistics_frame(cache, tmp_path / "net", query).set_index("name").value

    expected = _expected_opex(network)
    np.testing.assert_allclose(got[expected.index], expected, rtol=1e-12)


def test_a_zero_quadratic_cost_causes_no_second_scan(
    cache: RecordCache, tmp_path: Path
) -> None:
    write_record_dir(exportable(plain_network()), tmp_path / "net")
    with cache.open(tmp_path / "net") as reader:
        assert_one_scan(reader, statistics_query("opex", step="snapshot"))


def test_varying_efficiency_divides_each_snapshot(
    cache: RecordCache, tmp_path: Path
) -> None:
    network = _costed()
    write_record_dir(exportable(network), tmp_path / "net")

    got = (
        statistics_frame(
            cache, tmp_path / "net", statistics_query("emissions", groupby=["name"])
        )
        .set_index("name")
        .value
    )

    weights = network.snapshot_weightings["generators"]
    p = network.generators_t.p
    gas = p["gas1"] / network.generators_t.efficiency["gas1"] * weights
    np.testing.assert_allclose(got["gas1"], 0.2 * gas.sum(), rtol=1e-12)
    wind = p["wind1"] / 0.8 * weights
    np.testing.assert_allclose(got["wind1"], 0.1 * wind.sum(), rtol=1e-12)


def test_the_fall_of_a_store_is_kept_beside_the_generators(
    cache: RecordCache, records: dict[str, Path]
) -> None:
    query = statistics_query("emissions", groupby=["name"])
    for _ in range(2):
        frame = statistics_frame(cache, records["costed"], query)

    # From 6 MWh down to 5 - 5/3.
    np.testing.assert_allclose(
        frame.set_index("name").value["store1"], 0.3 * (1.0 + 5 / 3), rtol=1e-12
    )
    assert table_builds(cache, records["costed"], "product_") == {
        "product_factor_energy": 1,
        "product_stored_energy": 1,
    }


def test_the_three_revenue_directions_cause_one_build(
    cache: RecordCache, records: dict[str, Path]
) -> None:
    for direction in (None, "input", "output", "both"):
        statistics_frame(
            cache, records["costed"], statistics_query("revenue", direction=direction)
        )

    assert table_builds(cache, records["costed"], "product_") == {"product_revenue": 1}


def test_system_cost_after_opex_causes_no_second_pass(
    cache: RecordCache, records: dict[str, Path]
) -> None:
    statistics_frame(cache, records["costed"], statistics_query("opex"))
    first = table_builds(cache, records["costed"], "product_")
    statistics_frame(cache, records["costed"], statistics_query("system_cost"))

    assert first
    assert table_builds(cache, records["costed"], "product_") == first
    assert set(first.values()) == {1}


def test_a_failed_build_is_logged_and_keeps_nothing(
    cache: RecordCache, records: dict[str, Path], caplog: pytest.LogCaptureFixture
) -> None:
    with cache.open(records["costed"]) as reader:
        assert product_sums(reader, "broken", lambda: "SELECT broken") is None

    (logged,) = [r for r in caplog.records if r.name == "recordstats.sums"]
    assert logged.levelname == "WARNING"
    assert logged.exc_info


def test_curtailment_is_built_once_and_a_window_builds_nothing(
    cache: RecordCache, records: dict[str, Path]
) -> None:
    for metric in ("opex", "revenue", "curtailment", "emissions"):
        statistics_frame(
            cache, records["costed"], statistics_query(metric, window=WINDOW)
        )
    assert table_builds(cache, records["costed"], "product_") == {}
    for _ in range(2):
        statistics_frame(cache, records["costed"], statistics_query("curtailment"))

    assert table_builds(cache, records["costed"], "product_") == {
        "product_curtailment": 1
    }


@pytest.mark.parametrize("metric", ["curtailment", "capacity_factor"])
def test_a_second_figure_does_not_look_for_the_link_dispatch_again(
    cache: RecordCache, records: dict[str, Path], metric: str
) -> None:
    def looks() -> int:
        with cache.open(records["costed"]) as reader, RecordingReader(reader) as rec:
            rec.statistics(statistics_query(metric))
        return sum('"output_p"' in sql for sql in rec.asked)

    assert looks() > 0
    assert looks() == 0


@pytest.mark.parametrize(
    "options",
    [{}, {"step": "snapshot"}, {"window": WINDOW}, {"groupby_time": "none"}],
    ids=["whole", "step", "window", "none"],
)
@pytest.mark.parametrize("times", [1, 2])
def test_curtailment_at_another_port_still_subtracts_the_dispatch(
    cache: RecordCache,
    scanning: RecordCache,
    records: dict[str, Path],
    times: int,
    options: dict[str, object],
) -> None:
    def curtailed(kept: RecordCache, at_port: list[int]) -> pd.DataFrame:
        filters = {"components": ["Link"], "at_port": at_port}
        query = statistics_query("curtailment", filters=filters, **options)
        return statistics_frame(kept, records["costed"], query)

    expected = curtailed(scanning, [0])
    expected["value"] *= times
    for kept in (cache, scanning):
        assert_close(curtailed(kept, [1] * times), expected)


def test_an_atmosphere_balance_reads_the_kept_sums(
    cache: RecordCache, scanning: RecordCache, tmp_path: Path
) -> None:
    network = with_weightings(dispatch_network())
    network.add("Carrier", "co2")
    network.add("Bus", "atmosphere", carrier="co2", unit="t_co2")
    network.add("Generator", "vent", bus="atmosphere", carrier="co2", p_nom=5.0)
    network.add("Load", "leak", bus="atmosphere", carrier="co2", p_set=2.0)
    path = tmp_path / "net"
    write_record_dir(exportable(solved(network)), path)
    query = statistics_query("emissions")

    frame = statistics_frame(cache, path, query)

    assert not frame.empty
    assert_close(frame, statistics_frame(scanning, path, query))
    with cache.open(path) as reader:
        assert any(name.startswith("sums_p_") for name in reader.tables.builds)
