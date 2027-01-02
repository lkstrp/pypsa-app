"""Bus prices read from the kept withdrawals and price sums."""

from __future__ import annotations

import itertools
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd
import pytest

from recordstats.cache import RecordCache
from recordstats.limits import MAX_TABLE_BYTES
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
    assert_close,
    assert_one_scan,
    statistics_frame,
    statistics_query,
    table_builds,
)

if TYPE_CHECKING:
    from pathlib import Path

    import pypsa

    from recordstats.query import StatisticsQuery

# The networks are solved and written once, in one worker.
pytestmark = pytest.mark.xdist_group("recordstats-price-tables")

GROUPINGS: tuple[dict[str, object], ...] = (
    {},
    {"groupby": False},
    {"groupby": ["bus_carrier"]},
    {"groupby": ["bus_carrier", "name"], "filters": {"bus_carrier": "AC"}},
    {"groupby": ["bus_carrier"], "filters": {"bus_carrier": ["H2", "AC"]}},
)
REDUCTIONS: tuple[dict[str, object], ...] = (
    {},
    {"step": "snapshot"},
    {"step": "D"},
)
# Part of each network's snapshots, over two of the periods of `multi_period`.
WINDOWS = {
    "plain": {"start": "2024-01-01T01:00:00", "end": "2024-01-01T04:00:00"},
    "multi_period": {"start": "2030-01-01T01:00:00", "end": "2035-01-01T02:00:00"},
    "stochastic": {"start": "2015-01-01T03:00:00", "end": "2015-01-01T12:00:00"},
}


NETWORKS = {
    "plain": plain_network,
    "multi_period": BUILDERS["multi_period"],
    "stochastic": BUILDERS["stochastic_network"],
}


@pytest.fixture(scope="module")
def records(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    return write_networks(NETWORKS, tmp_path_factory.mktemp("prices"))


def _query(**options: object) -> StatisticsQuery:
    return statistics_query("prices", **options)


def _assert_as_scanned(
    cache: RecordCache, path: Path, queries: list[StatisticsQuery]
) -> None:
    scanning = RecordCache(table_bytes=0)
    try:
        for query in queries:
            frame = statistics_frame(cache, path, query)
            assert frame["value"].notna().any()
            assert_close(frame, statistics_frame(scanning, path, query))
        assert table_builds(scanning, path, "bus_") == {}
    finally:
        scanning.clear()


def _grid(network: str = "plain") -> list[StatisticsQuery]:
    return [
        _query(weighting=weighting, **grouping, **reduction)
        for weighting, grouping, reduction in itertools.product(
            ("load", "time"),
            GROUPINGS,
            (*REDUCTIONS, {"window": WINDOWS[network]}),
        )
    ]


@pytest.mark.parametrize("network", list(NETWORKS))
def test_kept_prices_answer_as_one_scan_does(
    cache: RecordCache, records: dict[str, Path], network: str
) -> None:
    _assert_as_scanned(cache, records[network], _grid(network))
    assert table_builds(cache, records[network], "bus_") == {
        "bus_withdrawal": 1,
        "bus_price_sums": 1,
    }


@pytest.mark.parametrize("weighting", ["load", "time"])
@pytest.mark.parametrize("network", list(NETWORKS))
def test_a_windowed_price_is_the_weighted_mean_of_its_snapshots(
    cache: RecordCache, records: dict[str, Path], network: str, weighting: str
) -> None:
    path, window = records[network], WINDOWS[network]
    rows = statistics_frame(cache, path, _query(groupby_time="none"))
    keys = [c for c in ("period", "scenario", "name") if c in rows]
    withdrawn = statistics_frame(
        cache,
        path,
        statistics_query("withdrawal", groupby=["bus"], groupby_time="none"),
    ).rename(columns={"bus": "name"})
    loads = withdrawn.groupby([*keys, "snapshot"])["value"].sum().rename("load")
    rows = rows.join(loads, on=[*keys, "snapshot"])
    with cache.open(path) as reader:
        objective = reader.weightings().set_index("snapshot")["objective"]
    rows["weight"] = rows["snapshot"].map(objective)
    if weighting == "load":
        rows["weight"] *= (
            rows["load"].fillna(0.0).where(rows["name"].isin(withdrawn["name"]), 1.0)
        )
    start, end = pd.Timestamp(window["start"]), pd.Timestamp(window["end"])
    rows = rows[(rows["snapshot"] >= start) & (rows["snapshot"] < end)]
    sums = rows.assign(value=rows["value"] * rows["weight"]).groupby(keys)
    expected = sums["value"].sum() / sums["weight"].sum()

    frame = statistics_frame(cache, path, _query(weighting=weighting, window=window))

    assert expected.notna().any()
    pd.testing.assert_series_equal(
        frame.set_index(keys)["value"].sort_index(),
        expected.sort_index(),
        check_names=False,
    )


def test_two_price_figures_cause_one_withdrawal_build(
    cache: RecordCache, records: dict[str, Path]
) -> None:
    ac = {"filters": {"bus_carrier": "AC"}}
    statistics_frame(cache, records["plain"], _query(step="snapshot", **ac))
    statistics_frame(cache, records["plain"], _query(filters={"bus_carrier": "H2"}))
    statistics_frame(cache, records["plain"], _query(step="D"))

    assert table_builds(cache, records["plain"], "bus_") == {
        "bus_withdrawal": 1,
        "bus_price_sums": 1,
    }


def test_time_weighting_and_a_window_keep_no_withdrawal(
    cache: RecordCache, records: dict[str, Path]
) -> None:
    for options in (
        {"weighting": "time"},
        {"weighting": "time", "step": "D"},
        {"groupby_time": "none"},
        {"window": {"start": "2024-01-01T01:00:00", "end": None}},
    ):
        statistics_frame(cache, records["plain"], _query(**options))

    assert table_builds(cache, records["plain"], "bus_") == {}


def test_a_grouped_price_in_a_window_reads_the_dispatch_once(
    cache: RecordCache, records: dict[str, Path]
) -> None:
    window = {"start": "2024-01-01T01:00:00", "end": None}
    with cache.open(records["plain"]) as reader:
        assert_one_scan(reader, _query(groupby=["bus_carrier"], window=window))


def test_price_sums_come_from_one_scan_without_room_for_the_withdrawals(
    records: dict[str, Path],
) -> None:
    # 5 buses by 6 snapshots of withdrawals do not fit, 5 sums do.
    cache = RecordCache(table_bytes=300)
    try:
        _assert_as_scanned(cache, records["plain"], _grid())
        assert table_builds(cache, records["plain"], "bus_") == {"bus_price_sums": 1}
    finally:
        cache.clear()


def test_a_bus_without_assets_weighs_one_and_an_idle_one_has_no_price(
    cache: RecordCache, tmp_path: Path
) -> None:
    network = with_weightings(dispatch_network())
    network.add("Bus", ["lonely", "idle"], carrier="AC")
    network.add("Load", "off", bus="idle", p_set=1.0, active=False)
    network = solved(network)
    ranks = np.arange(len(network.snapshots))
    network.buses_t.marginal_price["lonely"] = 10.0 + ranks
    network.buses_t.marginal_price["idle"] = 5.0
    write_record_dir(exportable(network), tmp_path / "net")
    weights = network.snapshot_weightings["objective"]
    expected = ((10.0 + ranks) * weights).sum() / weights.sum()

    for options in ({}, {"step": "D"}):
        frame = statistics_frame(cache, tmp_path / "net", _query(**options))
        values = frame.set_index("name").value
        assert values["lonely"] == pytest.approx(expected, rel=1e-12)
        assert np.isnan(values["idle"])
    _assert_as_scanned(cache, tmp_path / "net", _grid())


def _write_noisy(path: Path) -> tuple[pypsa.Network, np.ndarray, np.ndarray]:
    """Write a network whose bus `noisy` withdraws noise: it, the price, the noise."""
    network = with_weightings(dispatch_network())
    network.add("Bus", "noisy", carrier="AC")
    network.add("Load", "noise", bus="noisy", p_set=0.0)
    network = solved(network)
    ranks = np.arange(len(network.snapshots))
    price = 91.7 + ranks
    noise = 1.129305e-15 * (1.0 + ranks**2)
    network.buses_t.marginal_price["noisy"] = price
    network.loads_t.p["noise"] = noise
    write_record_dir(exportable(network), path)
    return network, price, noise


@pytest.mark.parametrize("table_bytes", [0, MAX_TABLE_BYTES])
def test_a_withdrawal_of_solver_noise_keeps_the_price_of_its_bus(
    tmp_path: Path, table_bytes: int
) -> None:
    network, price, noise = _write_noisy(tmp_path / "net")
    weights = network.snapshot_weightings["objective"].to_numpy() * noise
    mean = (weights * price).sum() / weights.sum()
    cache = RecordCache(table_bytes=table_bytes)

    try:
        for options, expected in (({"step": "snapshot"}, price), ({}, [mean])):
            frame = statistics_frame(cache, tmp_path / "net", _query(**options))
            values = frame[frame["name"] == "noisy"].value
            np.testing.assert_allclose(values, expected, rtol=1e-12)
    finally:
        cache.clear()


def test_a_revenue_of_solver_noise_is_the_priced_dispatch(tmp_path: Path) -> None:
    network, price, noise = _write_noisy(tmp_path / "net")
    weights = network.snapshot_weightings["objective"].to_numpy()
    query = statistics_query("revenue", groupby=["name"])
    cache = RecordCache()

    try:
        frame = statistics_frame(cache, tmp_path / "net", query)
    finally:
        cache.clear()

    values = frame[frame["name"] == "noise"].value
    np.testing.assert_allclose(values, [-(weights * noise * price).sum()], rtol=1e-12)


@pytest.mark.parametrize("table_bytes", [0, MAX_TABLE_BYTES])
def test_a_market_value_of_solver_noise_is_its_weighted_price(
    tmp_path: Path, table_bytes: int
) -> None:
    scales = {"idle15": 1e-15, "idle17": 1e-17, "idle19": 1e-19, "idle21": 1e-21}
    network = with_weightings(dispatch_network())
    network.add("Generator", list(scales), bus="a1", p_nom=5.0, carrier="wind")
    network = solved(network)
    ranks = np.arange(len(network.snapshots))
    price, shape = 91.7 + ranks, 1.0 + ranks**2
    network.buses_t.marginal_price["a1"] = price
    for name, scale in scales.items():
        network.generators_t.p[name] = scale * shape
    write_record_dir(exportable(network), tmp_path / "net")
    weights = network.snapshot_weightings
    revenue = np.average(shape * price, weights=weights["objective"])
    energy = np.average(shape, weights=weights["generators"])
    query = statistics_query("market_value", groupby=["name"])
    cache = RecordCache(table_bytes=table_bytes)

    try:
        frame = statistics_frame(cache, tmp_path / "net", query)
    finally:
        cache.clear()

    values = frame.set_index("name").value[list(scales)]
    np.testing.assert_allclose(values, revenue / energy, rtol=1e-6)


def test_the_kept_withdrawals_hold_every_bus_whatever_query_comes_first(
    records: dict[str, Path],
) -> None:
    frames = []
    for first in ({"filters": {"bus_carrier": "H2"}}, {}):
        cache = RecordCache()
        try:
            statistics_frame(cache, records["plain"], _query(step="snapshot", **first))
            frames.append(statistics_frame(cache, records["plain"], _query()))
        finally:
            cache.clear()
    pd.testing.assert_frame_equal(*frames, check_exact=True)
