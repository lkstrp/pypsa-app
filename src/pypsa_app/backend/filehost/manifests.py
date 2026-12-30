"""Zip manifests: what a zip link contains, kept in the cache service by digest."""

from __future__ import annotations

import hashlib
import json
import threading
import time
from dataclasses import dataclass
from typing import Any

from pypsa_app.backend.cache import get_cache_service
from pypsa_app.backend.filehost.tokens import BlobSource, WorkdirRef

MANIFEST_PREFIX = "filehost:zip:"
_MEMORY_LIMIT = 1024


@dataclass(frozen=True)
class ZipEntry:
    path: str
    mode: int
    size: int
    mtime_ns: int
    source: BlobSource | WorkdirRef


class _Memory:
    """In-process TTL map, for when the cache service stores nothing."""

    def __init__(self, limit: int = _MEMORY_LIMIT) -> None:
        self._limit = limit
        self._lock = threading.Lock()
        self._items: dict[str, tuple[float, Any]] = {}

    def get(self, key: str) -> Any:
        with self._lock:
            item = self._items.get(key)
            if item is None or item[0] <= time.monotonic():
                self._items.pop(key, None)
                return None
            return item[1]

    def set(self, key: str, value: Any, ttl: int) -> None:
        now = time.monotonic()
        with self._lock:
            if key not in self._items and len(self._items) >= self._limit:
                self._items = {k: v for k, v in self._items.items() if v[0] > now}
                while len(self._items) >= self._limit:
                    del self._items[min(self._items, key=lambda k: self._items[k][0])]
            self._items[key] = (now + ttl, value)


_memory = _Memory()


def cache_get(key: str) -> Any:
    """Return the cache service's value, else the in-process one.

    Blocking: use a thread.
    """
    value = get_cache_service().get(key)
    return value if value is not None else _memory.get(key)


def cache_set(key: str, value: Any, ttl: int) -> None:
    """Store in the cache service, or in-process when it stores nothing."""
    if not get_cache_service().set(key, value, ttl):
        _memory.set(key, value, ttl)


def _source_json(source: BlobSource | WorkdirRef) -> dict[str, Any]:
    if isinstance(source, BlobSource):
        return {"k": "b", "d": source.digest, "n": source.size}
    return {
        "k": "w",
        "p": source.path,
        "i": source.ino,
        "n": source.size,
        "m": source.mtime_ns,
        "c": source.ctime_ns,
        "d": source.digest,
    }


def _source_from_json(data: dict[str, Any]) -> BlobSource | WorkdirRef:
    if data["k"] == "b":
        return BlobSource(digest=data["d"], size=data["n"])
    return WorkdirRef(
        path=data["p"],
        ino=data["i"],
        size=data["n"],
        mtime_ns=data["m"],
        ctime_ns=data["c"],
        digest=data["d"],
    )


def _to_json(entries: list[ZipEntry]) -> list[dict[str, Any]]:
    return [
        {
            "p": e.path,
            "o": e.mode,
            "n": e.size,
            "m": e.mtime_ns,
            "s": _source_json(e.source),
        }
        for e in entries
    ]


def manifest_digest(entries: list[ZipEntry]) -> str:
    canonical = json.dumps(
        _to_json(entries), sort_keys=True, separators=(",", ":"), ensure_ascii=True
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def put_manifest(entries: list[ZipEntry], ttl: int) -> tuple[str, int]:
    """Store a manifest for `ttl` seconds, returns its digest and the zip's size.

    Blocking when the cache service is Redis: call off the event loop.
    """
    from pypsa_app.backend.filehost.zipstream import zip_layout  # noqa: PLC0415

    digest = manifest_digest(entries)
    cache_set(MANIFEST_PREFIX + digest, _to_json(entries), ttl)
    return digest, sum(s.size for s in zip_layout(entries))


def get_manifest(digest: str) -> list[ZipEntry] | None:
    """None when the manifest expired or never existed."""
    data = cache_get(MANIFEST_PREFIX + digest)
    if data is None:
        return None
    return [
        ZipEntry(
            path=d["p"],
            mode=d["o"],
            size=d["n"],
            mtime_ns=d["m"],
            source=_source_from_json(d["s"]),
        )
        for d in data
    ]
