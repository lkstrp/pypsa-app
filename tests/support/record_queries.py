"""Statistics queries against a `RecordCache`, and threads that share one."""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING

import pandas as pd

from recordstats.query import StatisticsQuery
from recordstats.reader import RecordReader

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from recordstats.cache import RecordCache

__all__ = [
    "RecordingReader",
    "assert_close",
    "assert_one_scan",
    "in_threads",
    "statistics_frame",
    "statistics_query",
    "table_builds",
]


def statistics_query(metric: str, **options: object) -> StatisticsQuery:
    """A query of one network that keeps its zero rows."""
    return StatisticsQuery(metric=metric, networks=["net"], drop_zero=False, **options)


def statistics_frame(
    cache: RecordCache, path: Path, query: StatisticsQuery
) -> pd.DataFrame:
    """The answer to `query` of the record at `path`, opened through `cache`."""
    with cache.open(path) as reader:
        return reader.statistics(query).frame


def table_builds(cache: RecordCache, path: Path, prefix: str) -> dict[str, int]:
    """How often each kept table named `prefix...` of the record was built."""
    with cache.open(path) as reader:
        builds = reader.tables.builds
        return {name: n for name, n in builds.items() if name.startswith(prefix)}


def assert_close(left: pd.DataFrame, right: pd.DataFrame) -> None:
    """Assert equal frames, up to the rounding of a kept sum."""
    pd.testing.assert_frame_equal(left, right, rtol=1e-12, atol=1e-9)


class RecordingReader(RecordReader):
    """A second reader of `reader`'s record that lists the SQL it runs in `asked`.

    A kept table is built on a cursor of its own, which only `tables.builds` shows.
    """

    def __init__(self, reader: RecordReader) -> None:
        super().__init__(reader.views, lambda: None)
        self.asked: list[str] = []

    def query(self, sql: str, params: dict[str, object] | None = None) -> pd.DataFrame:
        self.asked.append(sql)
        return super().query(sql, params)


def assert_one_scan(reader: RecordReader, query: StatisticsQuery) -> None:
    """Assert that `query` reads the series `p` once, table builds included."""
    with RecordingReader(reader) as recording:
        recording.statistics(query)
        series = f'"{recording.views.series_view("p")}"'
    assert sum(sql.count(series) for sql in recording.asked) == 1
    # These read no series.
    assert set(reader.tables.builds) <= {"buses", "ports", "snapshots"}


def in_threads(*works: Callable[[], None]) -> None:
    """Run each of `works` in its own thread and fail when one raises."""
    errors: list[BaseException] = []

    def run(work: Callable[[], None]) -> None:
        try:
            work()
        except BaseException as exc:  # noqa: BLE001 - reported below
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(work,)) for work in works]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
