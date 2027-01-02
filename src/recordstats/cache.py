"""The process-wide cache of opened records behind `open_record`.

A record's views are expensive to build and immutable once written, so one `RecordViews`
is shared by every reader of a record. The key carries the manifest's mtime, so a record
rewritten in place is a plain miss, and the new entry evicts the old one. A record that
lacks store files is kept until one of them is filled in. An entry evicted while a
reader still holds it is closed by the last release, never under it.

A record is opened outside the cache's lock, as that can copy files. Only readers of
the same record wait for it.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from weakref import WeakValueDictionary

from recordstats.limits import MAX_TABLE_BYTES

if TYPE_CHECKING:
    from pathlib import Path

    from recordstats.reader import RecordReader
    from recordstats.views import RecordViews

_Key = tuple["Path", int | None]


@dataclass
class _Entry:
    views: RecordViews
    users: int = 0
    evicted: bool = False
    # Links to store files the views lack, as they were not there yet.
    missing: list[Path] = field(default_factory=list)


def _stamp(path: Path) -> int | None:
    try:
        # A linked manifest points at a store file, all of which carry one mtime.
        return (path / "manifest.json").lstat().st_mtime_ns
    except OSError:
        return None


class RecordCache:
    """An LRU of `RecordViews` keyed by record path and manifest stamp."""

    def __init__(self, capacity: int = 8, table_bytes: int = MAX_TABLE_BYTES) -> None:
        self._capacity = capacity
        self._table_bytes = table_bytes
        self._entries: OrderedDict[_Key, _Entry] = OrderedDict()
        self._lock = threading.Lock()
        # Held while a record is opened, and kept only as long as a reader uses it.
        self._opening: WeakValueDictionary[_Key, threading.Lock] = WeakValueDictionary()
        self.misses = 0

    def open(self, path: Path) -> RecordReader:
        """Return a reader on the record at `path`.

        Its views are shared with other readers.
        """
        # Deferred so sizing the cache at startup never loads the engine.
        from recordstats.reader import RecordReader  # noqa: PLC0415
        from recordstats.record import missing_files, open_datarecord  # noqa: PLC0415
        from recordstats.views import RecordViews  # noqa: PLC0415

        key = (path.resolve(), _stamp(path))
        with self._lock:
            if (entry := self._hit(key)) is not None:
                return self._reader(entry, RecordReader)
            opening = self._opening.setdefault(key, threading.Lock())
        with opening:
            with self._lock:
                # Another reader may have opened it meanwhile.
                if (entry := self._hit(key)) is not None:
                    return self._reader(entry, RecordReader)
            record = open_datarecord(path)
            entry = _Entry(
                RecordViews(record, self._table_bytes),
                users=1,
                missing=missing_files(record),
            )
            with self._lock:
                self.misses += 1
                # A rewritten record's old entry is never hit again.
                for old in [k for k in self._entries if k[0] == key[0]]:
                    self._evict(self._entries.pop(old))
                self._entries[key] = entry
                self._trim()
                return self._reader(entry, RecordReader)

    def set_capacity(self, capacity: int) -> None:
        """Resize the cache, evicting from the least recently used end."""
        with self._lock:
            self._capacity = capacity
            self._trim()

    def clear(self) -> None:
        """Evict every entry, a busy one closing when its last reader does."""
        with self._lock:
            while self._entries:
                self._evict(self._entries.popitem(last=False)[1])

    def _hit(self, key: _Key) -> _Entry | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        if any(link.exists() for link in entry.missing):
            # A missing file has been filled in, which only a new open reads.
            self._evict(self._entries.pop(key))
            return None
        self._entries.move_to_end(key)
        entry.users += 1
        return entry

    def _reader(self, entry: _Entry, reader: type[RecordReader]) -> RecordReader:
        try:
            return reader(entry.views, lambda: self._release(entry))
        except BaseException:
            entry.users -= 1
            raise

    def _trim(self) -> None:
        while len(self._entries) > self._capacity:
            self._evict(self._entries.popitem(last=False)[1])

    @staticmethod
    def _evict(entry: _Entry) -> None:
        entry.evicted = True
        if entry.users == 0:
            entry.views.close()

    def _release(self, entry: _Entry) -> None:
        with self._lock:
            entry.users -= 1
            if entry.evicted and entry.users == 0:
                entry.views.close()


_CACHE = RecordCache()


def open_record(path: Path) -> RecordReader:
    """Return a reader on the record at `path`, through the process cache."""
    return _CACHE.open(path)


def record_cache_misses() -> int:
    """How many opens the process cache has served by building the views."""
    return _CACHE.misses


def set_cache_capacity(capacity: int) -> None:
    """Resize the process cache."""
    _CACHE.set_capacity(capacity)


def clear_record_cache() -> None:
    """Evict every cached record."""
    _CACHE.clear()
