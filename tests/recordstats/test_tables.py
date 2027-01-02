"""The tables an opened record keeps, its series views and the repeatable sum."""

from __future__ import annotations

import math
import os
import shutil
import threading
from typing import TYPE_CHECKING

import duckdb
import numpy as np
import pandas as pd
import pypsa
import pytest

from recordstats import set_record_link_roots
from recordstats.aggregate import exact_sum, fine_sum
from recordstats.assets import prepare
from recordstats.cache import RecordCache
from recordstats.errors import RecordReadError
from recordstats.query import StatisticsQuery
from tests.recordstats.networks import (
    dispatch_network,
    solved,
    write_record_dir,
)
from tests.support.record_queries import (
    in_threads,
    statistics_frame,
    statistics_query,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from duckdb import DuckDBPyConnection

# The network is solved and written once, in one worker.
pytestmark = pytest.mark.xdist_group("recordstats-tables")


@pytest.fixture(scope="module")
def network() -> pypsa.Network:
    return solved(dispatch_network())


@pytest.fixture(scope="module")
def path(network: pypsa.Network, tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("tables") / "record"
    write_record_dir(network, out)
    return out


def _one_row(cursor: DuckDBPyConnection, table: str) -> None:
    cursor.execute(f"CREATE TABLE {table} AS SELECT 1 AS x")


def test_eight_threads_asking_for_one_table_build_it_once(
    cache: RecordCache, path: Path
) -> None:
    started = threading.Barrier(8)
    counts: list[int] = []

    def work() -> None:
        with cache.open(path) as reader:
            started.wait(30)
            table = reader.tables.ports()
            counts.append(int(reader.query(f"SELECT count(*) AS n FROM {table}").n[0]))

    in_threads(*[work] * 8)

    assert len(set(counts)) == 1
    assert counts[0] > 0
    with cache.open(path) as reader:
        assert reader.tables.builds["ports"] == 1
        assert reader.tables.builds["buses"] == 1


def test_a_failed_build_leaves_nothing_and_is_retried(
    cache: RecordCache, path: Path
) -> None:
    def broken(cursor: DuckDBPyConnection, table: str) -> None:
        _one_row(cursor, table)
        cursor.execute("SELECT * FROM no_such_table")

    with cache.open(path) as reader:
        with pytest.raises(RecordReadError):
            reader.tables.kept("t", 1, 1, broken)
        assert reader.tables.builds["t"] == 0

        table = reader.tables.kept("t", 1, 1, _one_row)

        assert table is not None
        assert reader.query(f"SELECT x FROM {table}").x.tolist() == [1]
        assert reader.tables.builds["t"] == 1


def test_a_table_over_the_limit_is_never_built(path: Path) -> None:
    cache = RecordCache(table_bytes=100)
    calls: list[str] = []

    def build(cursor: DuckDBPyConnection, table: str) -> None:
        calls.append(table)
        _one_row(cursor, table)

    with cache.open(path) as reader:
        assert reader.tables.kept("big", 11, 10, build) is None
        assert not calls
        assert reader.tables.builds["big"] == 0
        assert reader.tables.kept("fits", 10, 10, build) is not None
        # The tables that scale with the network ignore the limit.
        for table in (
            reader.tables.snapshots(),
            reader.tables.buses(),
            reader.tables.ports(),
        ):
            assert len(reader.query(f"SELECT * FROM {table}"))
    cache.clear()


def test_two_readers_see_the_same_table(cache: RecordCache, path: Path) -> None:
    with cache.open(path) as first, cache.open(path) as second:
        assert first.tables is second.tables
        table = first.tables.kept("t", 1, 1, _one_row)
        assert second.tables.kept("t", 1, 1, _one_row) == table
        assert second.query(f"SELECT x FROM {table}").x.tolist() == [1]
        assert second.tables.builds["t"] == 1


def test_closing_the_last_reader_of_an_evicted_record_drops_its_tables(
    path: Path, tmp_path: Path
) -> None:
    other = tmp_path / "other"
    shutil.copytree(path, other)
    cache = RecordCache(capacity=1)
    first = cache.open(path)
    table = first.tables.kept("t", 1, 1, _one_row)
    con = first.views.con

    cache.open(other).close()

    assert first.query(f"SELECT x FROM {table}").x.tolist() == [1]
    first.close()
    with pytest.raises(duckdb.Error):
        con.execute(f"SELECT x FROM {table}")
    cache.clear()


def test_opening_a_rewritten_record_drops_the_old_tables(
    cache: RecordCache, path: Path, tmp_path: Path
) -> None:
    record = tmp_path / "record"
    shutil.copytree(path, record)
    with cache.open(record) as first:
        table = first.tables.kept("t", 1, 1, _one_row)
        con = first.views.con
    manifest = record / "manifest.json"
    stamp = manifest.stat().st_mtime_ns + 5_000_000_000
    os.utime(manifest, ns=(stamp, stamp))

    cache.open(record).close()

    with pytest.raises(duckdb.Error):
        con.execute(f"SELECT x FROM {table}")


def test_snapshots_are_numbered_by_period_and_snapshot(
    cache: RecordCache, tmp_path: Path
) -> None:
    network = pypsa.Network()
    # Both periods hold the same timestamps, so neither column alone orders them.
    stamps = pd.date_range("2024-01-01", periods=3, freq="h")
    network.set_snapshots(pd.MultiIndex.from_product([[2030, 2040], stamps]))
    write_record_dir(network, tmp_path / "record")

    with cache.open(tmp_path / "record") as reader:
        table = reader.tables.snapshots()
        frame = reader.query(f"SELECT * FROM {table} ORDER BY sid")

    assert list(frame.columns) == [
        "sid",
        "period",
        "snapshot",
        "objective",
        "generators",
        "stores",
    ]
    assert frame.sid.tolist() == list(range(1, len(network.snapshots) + 1))
    pairs = list(zip(frame.period, frame.snapshot, strict=True))
    assert pairs == list(network.snapshots)


def test_the_port_table_numbers_ports_assets_and_groups(
    cache: RecordCache, path: Path
) -> None:
    with cache.open(path) as reader:
        ports = reader.query(f"SELECT * FROM {reader.tables.ports()} ORDER BY pid")

    assert ports.pid.tolist() == list(range(1, len(ports) + 1))
    port_0 = ports[ports.port_index == 0].set_index(["component", "name"]).pid
    for row in ports.itertuples():
        assert row.aid == port_0[row.component, row.name]
    keys = ["component", "scenario", "carrier", "bus_carrier", "port_index"]
    groups = ports.groupby(keys, dropna=False).gid.unique()
    assert all(len(g) == 1 for g in groups)
    assert ports.gid.nunique() == len(groups)


def test_a_query_keeps_the_record_wide_port_numbers(
    cache: RecordCache, path: Path
) -> None:
    query = StatisticsQuery(metric="supply", networks=["n"], filters={"at_port": [1]})
    with cache.open(path) as reader:
        ctx = prepare(reader, query, ["Line", "Link"], ("carrier",))
        selected = reader.query(f"SELECT * FROM {ctx.ports} ORDER BY pid")
        whole = reader.query(f"SELECT * FROM {reader.tables.ports()}")

    assert set(selected.port_index) == {1}
    expected = whole[whole.pid.isin(selected.pid)].sort_values("pid")
    pd.testing.assert_frame_equal(
        selected, expected.reset_index(drop=True), check_dtype=False
    )


@pytest.mark.parametrize("mode", ["sum", "mean", "none"])
def test_a_port_named_twice_counts_twice(
    cache: RecordCache, path: Path, mode: str
) -> None:
    def supply(at_port: list[int]) -> pd.DataFrame:
        query = statistics_query(
            "supply",
            groupby_time=mode,
            filters={"at_port": at_port, "components": ["Line", "Link"]},
        )
        return statistics_frame(cache, path, query)

    once, twice = supply([1]), supply([1, 1])

    assert len(once)
    pd.testing.assert_frame_equal(twice, once.assign(value=once.value * 2))


def test_series_view_reads_the_records_own_frame(
    cache: RecordCache, path: Path, network: pypsa.Network
) -> None:
    with cache.open(path) as reader:
        component, port = reader.views.series_address("Link", "p1")
        assert (component, port) == ("p", 1)
        assert reader.views.series_address("Generator", "p") == ("p", 0)
        assert reader.views.series_address("Generator", "no_such") is None
        view = reader.views.series_view("p")
        frame = reader.query(f'SELECT * FROM "{view}" WHERE port = 1')
        absent = reader.query(f'SELECT * FROM "{reader.views.series_view("nothing")}"')

    columns = ["name", "port", "scenario", "snapshot", "period", "value"]
    assert list(frame.columns) == columns
    assert list(absent.columns) == columns
    assert absent.empty
    links = frame[frame.name.isin(network.links.index)]
    stored = links.set_index(["name", "snapshot"]).value
    flows = network.links_t.p1
    expected = [flows.loc[snapshot, name] for name, snapshot in stored.index]
    assert len(stored)
    np.testing.assert_allclose(stored, expected)


def _sums(
    con: DuckDBPyConnection,
    values: list[float],
    total: Callable[[str], str] = exact_sum,
) -> float | None:
    con.execute("CREATE TABLE v (x DOUBLE)")
    # Bound one by one, as a pandas column would turn NaN into NULL.
    for value in values:
        con.execute("INSERT INTO v VALUES ($x)", {"x": value})
    return con.execute(f"SELECT {total('x')} FROM v").fetchone()[0]


def _grouped_values(values: np.ndarray, con: DuckDBPyConnection) -> None:
    con.execute("CREATE OR REPLACE TABLE v (g BIGINT, x DOUBLE)")
    frame = pd.DataFrame({"g": np.arange(len(values)) % 3, "x": values})
    con.register("frame", frame)
    con.execute("INSERT INTO v SELECT * FROM frame")


@pytest.mark.parametrize("total", [exact_sum, fine_sum], ids=lambda f: f.__name__)
@pytest.mark.parametrize("magnitude", [1e-3, 1.0, 1e9, 1e15])
def test_exact_sum_repeats_and_matches_fsum(
    magnitude: float, total: Callable[[str], str]
) -> None:
    rng = np.random.default_rng(0)
    values = rng.normal(0.0, magnitude, 600_000)
    con = duckdb.connect(config={"threads": 8})
    _grouped_values(values, con)
    query = f"SELECT g, {total('x')} AS s FROM v GROUP BY g ORDER BY g"

    results = [con.execute(query).fetchall() for _ in range(5)]
    con.execute("CREATE OR REPLACE TABLE v AS SELECT * FROM v ORDER BY x")
    results.append(con.execute(query).fetchall())

    assert all(r == results[0] for r in results)
    for g, found in results[0]:
        group = values[g::3]
        assert abs(found - math.fsum(group)) <= 1e-15 * math.fsum(np.abs(group))


@pytest.mark.parametrize("total", [exact_sum, fine_sum], ids=lambda f: f.__name__)
@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ([1.0, float("nan"), 2.0], float("nan")),
        ([1.0, float("inf")], float("inf")),
        ([float("-inf"), 1e20], float("-inf")),
        ([float("inf"), float("-inf")], float("nan")),
        ([1e20, 1e20, -5.0], 2e20),
        ([1e30, -1.0], 1e30),
        ([-1.0, 0.5], -0.5),
        ([-1e-9, -1e-9], -2e-9),
        ([2.0**50, -(2.0**50), 0.25], 0.25),
        ([0.1, 0.2, -0.3], math.fsum([0.1, 0.2, -0.3])),
    ],
    ids=str,
)
def test_exact_sum_of_unusual_values(
    values: list[float], expected: float, total: Callable[[str], str]
) -> None:
    found = _sums(duckdb.connect(), values, total)

    assert found == pytest.approx(expected, rel=1e-15, abs=1e-18, nan_ok=True)


def test_exact_sum_of_an_empty_group_is_null() -> None:
    assert _sums(duckdb.connect(), []) is None


def _supply(components: list[str], **filters: object) -> StatisticsQuery:
    return statistics_query("supply", filters={"components": components, **filters})


@pytest.mark.parametrize("link_first", [False, True], ids=["generator", "link"])
def test_an_unreadable_file_refuses_only_the_queries_that_read_it(
    cache: RecordCache, path: Path, tmp_path: Path, *, link_first: bool
) -> None:
    broken, store = tmp_path / "record", tmp_path / "store"
    shutil.copytree(path, broken)
    store.mkdir()
    data = broken / "attributes" / "efficiency.parquet"
    data.unlink()
    data.symlink_to(store / "blob")
    # Only a Link's ports past the first read `efficiency`.
    answered = [
        _supply(["Generator"]),
        _supply(["Link"], at_port=[0]),
        _supply(["Generator", "Line"], at_port="all"),
    ]
    refused = _supply(["Link"], at_port=[1])
    expected = [statistics_frame(cache, path, query) for query in answered]

    set_record_link_roots(lambda: store)
    try:
        for _ in range(2):
            if link_first:
                with pytest.raises(RecordReadError):
                    statistics_frame(cache, broken, refused)
            for query, frame in zip(answered, expected, strict=True):
                pd.testing.assert_frame_equal(
                    statistics_frame(cache, broken, query), frame
                )
            with pytest.raises(RecordReadError):
                statistics_frame(cache, broken, refused)
    finally:
        set_record_link_roots()
