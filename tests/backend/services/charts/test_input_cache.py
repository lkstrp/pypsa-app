"""The chart render cache: one entry point keyed on the salt, definition and version."""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend.schemas.charts import ChartPayload, TableData
from pypsa_app.backend.services.charts import cache
from pypsa_app.backend.services.charts.cache import (
    ENGINE_SALT,
    cache_key,
    cached_payload,
)
from tests.support.memo_cache import MemoCache, installed_memo_cache

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture(autouse=True)
def memo() -> Iterator[MemoCache]:
    cache.lru.current()._store.clear()
    with installed_memo_cache() as memo:
        yield memo


def _payload(tag: str) -> ChartPayload:
    data = TableData(columns=["a"], rows=[[tag]], encoding={"x": "a"})
    return ChartPayload(data=data, unit="", notes=[], carriers={}, title=None)


def test_the_same_version_hits_the_cache_and_a_changed_version_misses() -> None:
    calls: list[str] = []

    def compute(tag: str) -> Any:
        def run() -> ChartPayload:
            calls.append(tag)
            return _payload(tag)

        return run

    dump = {"source": "table"}
    cached_payload(dump, "v1", compute("first"), model=ChartPayload, prefix="chart")
    cached_payload(dump, "v1", compute("again"), model=ChartPayload, prefix="chart")
    cached_payload(dump, "v2", compute("changed"), model=ChartPayload, prefix="chart")

    assert calls == ["first", "changed"]


def test_the_key_hashes_the_salt_the_definition_the_version_and_the_tiles() -> None:
    dump = {"source": "table"}
    digest = hashlib.sha256(
        json.dumps([ENGINE_SALT, dump, "v1", "none"], sort_keys=True).encode()
    ).hexdigest()

    assert cache_key(dump, "v1", "chart") == f"chart:{digest}"
    assert ENGINE_SALT == "17"
