"""The sums an opened record keeps per port, and the one scan beside them."""

from __future__ import annotations

import itertools
import shutil
import threading
from functools import partial
from typing import TYPE_CHECKING

import duckdb
import numpy as np
import pandas as pd
import pytest

from recordstats.sums import port_sums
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
    in_threads,
    statistics_frame,
    statistics_query,
    table_builds,
)

if TYPE_CHECKING:
    from pathlib import Path

    import pypsa

    from recordstats.cache import RecordCache

# The networks are solved and written once, in one worker.
pytestmark = pytest.mark.xdist_group("recordstats-sums")

METRICS = (
    "energy_balance",
    "supply",
    "withdrawal",
    "transmission",
    "capacity_factor",
    "market_value",
)
VARIANTS: tuple[dict[str, object], ...] = (
    {},
    {"groupby_time": "mean"},
    {"groupby_time": "sum"},
    {"groupby": False},
    {"groupby": ["bus", "carrier"], "filters": {"at_port": "all"}},
    {"filters": {"bus_carrier": "AC"}},
)


NETWORKS = {
    "plain": plain_network,
    "multi_period": BUILDERS["multi_period"],
    "stochastic": BUILDERS["stochastic_network"],
}


@pytest.fixture(scope="module")
def records(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    return write_networks(NETWORKS, tmp_path_factory.mktemp("sums"))


@pytest.mark.parametrize("network", list(NETWORKS))
@pytest.mark.parametrize("metric", METRICS)
def test_kept_sums_answer_as_one_scan_does(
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
    # No branch of the stochastic network joins two buses of one carrier.
    if (network, metric) != ("stochastic", "transmission"):
        assert table_builds(cache, records[network], "sums_")


def test_two_threads_build_one_sum_of_the_power_series(
    cache: RecordCache, records: dict[str, Path]
) -> None:
    started = threading.Barrier(2)

    def work(metric: str) -> None:
        with cache.open(records["plain"]) as reader:
            started.wait(30)
            reader.statistics(statistics_query(metric))

    in_threads(partial(work, "supply"), partial(work, "withdrawal"))

    assert list(table_builds(cache, records["plain"], "sums_").values()) == [1]


def test_no_sums_are_kept_over_the_limit_or_for_a_window_or_step(
    cache: RecordCache, scanning: RecordCache, records: dict[str, Path]
) -> None:
    window = {"start": "2024-01-01T01:00:00", "end": None}
    for options in ({"window": window}, {"step": "D"}, {"groupby_time": "none"}):
        statistics_frame(cache, records["plain"], statistics_query("supply", **options))
    statistics_frame(scanning, records["plain"], statistics_query("supply"))
    assert table_builds(scanning, records["plain"], "sums_") == {}
    assert table_builds(cache, records["plain"], "sums_") == {}


def test_equal_weightings_share_one_table(cache: RecordCache, tmp_path: Path) -> None:
    network = dispatch_network()
    network.snapshot_weightings["objective"] = 2.0
    network.snapshot_weightings["generators"] = 2.0
    network.snapshot_weightings["stores"] = 3.0
    write_record_dir(solved(network), tmp_path / "net")

    with cache.open(tmp_path / "net") as reader:
        names = {
            weighting: port_sums(reader, "p", weighting)
            for weighting in ("objective", "generators", "stores")
        }
        builds = sum(
            reader.tables.builds[n] for n in reader.tables.builds if "sum" in n
        )

    assert names["objective"] == names["generators"] != names["stores"]
    assert builds == 2


def _port_rows(cache: RecordCache, path: Path) -> pd.DataFrame:
    with cache.open(path) as reader:
        table = port_sums(reader, "p", "generators")
        ports = reader.tables.ports()
        return reader.query(
            f"SELECT p.name, p.port_index, s.net, s.pos, s.neg FROM {table} s "
            f"JOIN {ports} p USING (pid)"
        ).set_index(["name", "port_index"])


def test_port_sums_are_the_weighted_series_split_by_its_sign(
    cache: RecordCache, records: dict[str, Path], tmp_path: Path
) -> None:
    network = solved(with_weightings(dispatch_network()))
    write_record_dir(network, tmp_path / "net")

    rows = _port_rows(cache, tmp_path / "net")

    weights = network.snapshot_weightings["generators"]
    flow = network.links_t.p1["electro1"] * weights
    row = rows.loc[("electro1", 1)]
    np.testing.assert_allclose(
        [row.net, row.pos, row.neg],
        [flow.sum(), flow.clip(lower=0).sum(), -flow.clip(upper=0).sum()],
        rtol=1e-14,
    )


def test_a_fractional_or_negative_sign_applies_after_the_sum(
    cache: RecordCache, scanning: RecordCache, tmp_path: Path
) -> None:
    network, *generators = _two_generators()
    # Set after solving, as the model has no room for a negative sign.
    network.generators.loc[generators, "sign"] = [-0.5, 0.25]
    write_record_dir(network, tmp_path / "net")
    for metric in ("energy_balance", "supply", "withdrawal"):
        query = statistics_query(
            metric, groupby=["name"], filters={"components": ["Generator"]}
        )
        frame = statistics_frame(cache, tmp_path / "net", query)
        assert_close(frame, statistics_frame(scanning, tmp_path / "net", query))
        weights = network.snapshot_weightings["generators"]
        signed = network.generators_t.p[generators] * [-0.5, 0.25]
        clipped = {
            "energy_balance": signed,
            "supply": signed.clip(lower=0),
            "withdrawal": -signed.clip(upper=0),
        }[metric]
        expected = clipped.mul(weights, axis=0).sum()
        got = frame.set_index("name").value[generators]
        np.testing.assert_allclose(got, expected, rtol=1e-12)


def _two_generators() -> tuple[pypsa.Network, str, str]:
    """A solved network with two generators the record stores dispatch rows for."""
    network = with_weightings(dispatch_network())
    network.add("Generator", "second", bus="a1", p_nom=5.0, carrier="wind")
    network = solved(network)
    first = network.generators.index[network.generators.active][0]
    second = "second"
    ranks = np.arange(len(network.snapshots))
    network.generators_t.p[first] = 3.0 + ranks / 7
    network.generators_t.p[second] = 2.0 - ranks / 3
    return network, first, second


def _overwrite_power(record: Path, name: str, value: float) -> None:
    """Set `name`'s dispatch in the second snapshot to `value`."""
    frame = record / "outputs" / "p.parquet"
    if not frame.exists():
        frame = record / "attributes" / "p.parquet"
    changed = frame.with_name("changed.parquet")
    with duckdb.connect() as con:
        con.execute(f"CREATE TABLE p AS SELECT * FROM read_parquet('{frame}')")
        con.execute(
            "UPDATE p SET value = ? WHERE connection.entity = ? AND snapshot = "
            "(SELECT DISTINCT snapshot FROM p ORDER BY snapshot LIMIT 1 OFFSET 1)",
            [value, name],
        )
        con.execute(f"COPY p TO '{changed}' (FORMAT parquet)")
    changed.replace(frame)


@pytest.mark.parametrize(
    "unusual", [np.nan, np.inf, 2.0**50], ids=["nan", "inf", "big"]
)
def test_an_unusual_value_in_one_port_answers_as_the_scan_does(
    cache: RecordCache, scanning: RecordCache, tmp_path: Path, unusual: float
) -> None:
    network, first, second = _two_generators()
    write_record_dir(network, tmp_path / "net")
    # Written into the file, since the writer drops a NaN.
    _overwrite_power(tmp_path / "net", first, unusual)
    for metric in ("energy_balance", "supply", "withdrawal", "capacity_factor"):
        query = statistics_query(
            metric, groupby=["name"], filters={"components": ["Generator"]}
        )
        frame = statistics_frame(cache, tmp_path / "net", query)
        assert_close(frame, statistics_frame(scanning, tmp_path / "net", query))
        # A NaN drops its port from the group, here the port's own.
        if np.isnan(unusual):
            values = frame.set_index("name").value
            assert values[first] == 0.0
            assert metric == "withdrawal" or values[second] > 0.0


def test_a_rewritten_record_gives_the_new_sums(
    cache: RecordCache, tmp_path: Path
) -> None:
    network = solved(dispatch_network())
    write_record_dir(network, tmp_path / "net")
    before = statistics_frame(cache, tmp_path / "net", statistics_query("supply"))
    network.generators_t.p *= 2.0
    shutil.rmtree(tmp_path / "net")
    write_record_dir(network, tmp_path / "net")

    after = statistics_frame(cache, tmp_path / "net", statistics_query("supply"))

    generators = before.component == "Generator"
    np.testing.assert_allclose(after[generators].value, 2.0 * before[generators].value)


def _spread() -> pypsa.Network:
    """Six snapshots over four months, some days and weeks holding two."""
    stamps = [
        "2024-01-01 00:00",
        "2024-01-01 12:00",
        "2024-01-03 00:00",
        "2024-02-10 00:00",
        "2024-02-11 00:00",
        "2024-04-01 00:00",
    ]
    network = dispatch_network(snapshots=pd.DatetimeIndex(stamps))
    network.add("Generator", "idle", bus="a1", p_nom=5.0, carrier="wind", active=False)
    return solved(with_weightings(network))


STEPS: tuple[dict[str, object], ...] = (
    {"step": "D"},
    {"step": "W", "groupby_time": "mean"},
    {"step": "M", "groupby_time": "sum"},
    {"step": "snapshot"},
    {"groupby_time": "none"},
)
GROUPED: tuple[dict[str, object], ...] = (
    {},
    {"groupby": ["carrier"]},
    {"groupby": ["bus_carrier"], "filters": {"bus_carrier": "AC"}},
    {"filters": {"carrier": ["wind", "solar"]}},
    {"filters": {"components": ["Link", "Generator"]}},
    {"filters": {"at_port": 1}},
)


def _group_builds(cache: RecordCache, path: Path) -> int:
    with cache.open(path) as reader:
        return reader.tables.builds["group_series"]


@pytest.mark.parametrize("network", ["spread", "multi_period", "stochastic"])
@pytest.mark.parametrize("metric", ["energy_balance", "supply", "withdrawal"])
def test_the_group_series_answers_as_the_scan_does(
    cache: RecordCache,
    scanning: RecordCache,
    records: dict[str, Path],
    tmp_path: Path,
    network: str,
    metric: str,
) -> None:
    path = records.get(network)
    if path is None:
        path = tmp_path / "net"
        write_record_dir(exportable(_spread()), path)
    for step, grouped in itertools.product(STEPS, GROUPED):
        query = statistics_query(metric, **step, **grouped)
        assert_close(
            statistics_frame(cache, path, query),
            statistics_frame(scanning, path, query),
        )
    assert _group_builds(scanning, path) == 0
    assert _group_builds(cache, path) == 1


def test_the_group_series_is_built_only_for_a_query_it_answers(
    cache: RecordCache, records: dict[str, Path]
) -> None:
    window = {"start": "2024-01-01T01:00:00", "end": None}
    for options in (
        {"step": "D", "window": window},
        {"groupby_time": "none", "window": window},
        {"groupby_time": "sum"},
        *({"step": "D", "groupby": [g]} for g in ("bus", "name", "unit")),
        {"step": "D", "groupby": False},
        {"step": "D", "filters": {"at_port": [1, 1]}},
    ):
        statistics_frame(cache, records["plain"], statistics_query("supply", **options))
    assert _group_builds(cache, records["plain"]) == 0


@pytest.mark.parametrize(
    "unusual", [np.nan, np.inf, 2.0**50], ids=["nan", "inf", "big"]
)
def test_an_unusual_value_answers_a_stepped_query_as_the_scan_does(
    cache: RecordCache, scanning: RecordCache, tmp_path: Path, unusual: float
) -> None:
    network, first, _second = _two_generators()
    write_record_dir(network, tmp_path / "net")
    _overwrite_power(tmp_path / "net", first, unusual)
    for metric in ("energy_balance", "supply", "withdrawal"):
        query = statistics_query(metric, groupby_time="none")
        frame = statistics_frame(cache, tmp_path / "net", query)
        assert_close(frame, statistics_frame(scanning, tmp_path / "net", query))
    # The answer to whether the series is finite is kept too.
    assert _group_builds(cache, tmp_path / "net") == 1
