"""The chart render cache: an in-process LRU in front of the Redis layer.

The key holds the engine salt and the bound version, so neither a source
change nor a reconverted record or changed file ever serves an old payload.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections import OrderedDict
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.cache import get_cache_service
from pypsa_app.backend.process_state import Holder
from pypsa_app.backend.schemas.charts import ChartPayload
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

__all__ = ["ENGINE_SALT", "cache_key", "cached_payload"]

# Bump whenever a source changes its payload, so old cached renders are not served.
ENGINE_SALT = "14"

_MAX_ENTRIES = 256


def cache_key(definition_dump: Mapping[str, Any], version: str) -> str:
    """Return a stable key over the engine salt, definition, bound version and tiles.

    The tiles are the tile build a map's ground is read from.
    """
    payload = [ENGINE_SALT, definition_dump, version, settings.app.osm_tiles_url]
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return f"chart:{digest}"


class _Lru:
    """Thread-safe in-process LRU over rendered payloads."""

    def __init__(self, max_size: int) -> None:
        self._max_size = max_size
        self._store: OrderedDict[str, ChartPayload] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: str) -> ChartPayload | None:
        with self._lock:
            if key not in self._store:
                return None
            self._store.move_to_end(key)
            return self._store[key]

    def set(self, key: str, value: ChartPayload) -> None:
        with self._lock:
            self._store[key] = value
            self._store.move_to_end(key)
            if len(self._store) > self._max_size:
                self._store.popitem(last=False)


lru: Holder[_Lru] = Holder(lambda: _Lru(max_size=_MAX_ENTRIES))


def cached_payload(
    definition_dump: Mapping[str, Any],
    version: str,
    compute: Callable[[], ChartPayload],
    keep: Callable[[ChartPayload], bool] = lambda _: True,
) -> ChartPayload:
    """Return `compute()`'s payload, cached by `cache_key` when `keep` allows it."""
    key = cache_key(definition_dump, version)
    local = lru.current()

    hit = local.get(key)
    if hit is not None:
        return hit

    cached = get_cache_service().get(key)
    if cached is not None:
        payload = ChartPayload.model_validate(cached)
        local.set(key, payload)
        return payload

    payload = compute()
    if not keep(payload):
        return payload
    local.set(key, payload)
    get_cache_service().set(
        key, payload.model_dump(mode="json"), ttl=settings.infra.chart_cache_ttl
    )
    return payload
