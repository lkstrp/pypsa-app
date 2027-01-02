"""Session-scoped statistics fixtures: each network is solved once per worker."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from recordstats.cache import RecordCache
from tests.recordstats.fixtures import items_under, require_stats_group, stats_fixtures

if TYPE_CHECKING:
    from collections.abc import Iterator

__all__ = ["stats_fixtures"]


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    require_stats_group(items_under(Path(__file__).parent, items))


@pytest.fixture
def cache() -> Iterator[RecordCache]:
    """A record cache of the test's own."""
    cache = RecordCache()
    yield cache
    cache.clear()


@pytest.fixture
def scanning() -> Iterator[RecordCache]:
    """A record cache that keeps no table, so every query scans."""
    cache = RecordCache(table_bytes=0)
    yield cache
    cache.clear()
