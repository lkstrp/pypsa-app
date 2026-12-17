"""Bounded caches of per-batch results.

Listing batches then does not reload rows, rerun the bootstrap or recompare
every batch on every poll.
"""

from __future__ import annotations

from collections import OrderedDict
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Hashable

    from console.evals.records import TrialRow
    from console.evals.results import BatchChange, BatchNumbers
    from console.store.batches import BatchRecord

# Above the batch list's maximum limit, or a full page evicts itself every poll.
_CAPACITY = 1024


class _Lru[V]:
    def __init__(self, capacity: int) -> None:
        self._capacity = capacity
        self._entries: OrderedDict[Hashable, V] = OrderedDict()

    def get(self, key: Hashable, build: Callable[[], V]) -> V:
        if key in self._entries:
            self._entries.move_to_end(key)
            return self._entries[key]
        found = build()
        self._entries[key] = found
        while len(self._entries) > self._capacity:
            self._entries.popitem(last=False)
        return found


def _key(record: BatchRecord, count: int) -> Hashable:
    return (record.batch, record.state, record.finished_at, count)


class ResultsCache:
    """Keyed by batch, state, finish time and row count, so running batches refresh."""

    def __init__(self, capacity: int = _CAPACITY) -> None:
        self._rows: _Lru[list[TrialRow]] = _Lru(capacity)
        self._numbers: _Lru[BatchNumbers] = _Lru(capacity)
        self._changes: _Lru[BatchChange] = _Lru(capacity)

    def rows(
        self, record: BatchRecord, count: int, build: Callable[[], list[TrialRow]]
    ) -> list[TrialRow]:
        """Return the batch's rows, `count` being its recorded interview count."""
        return self._rows.get(_key(record, count), build)

    def numbers(
        self,
        record: BatchRecord,
        rows: list[TrialRow],
        build: Callable[[], BatchNumbers],
    ) -> BatchNumbers:
        return self._numbers.get(_key(record, len(rows)), build)

    def change(
        self,
        record: BatchRecord,
        rows: list[TrialRow],
        previous: BatchRecord,
        build: Callable[[], BatchChange],
    ) -> BatchChange:
        """Return the change of `record` against `previous`, a finished batch."""
        key = (_key(record, len(rows)), previous.batch, previous.finished_at)
        return self._changes.get(key, build)
