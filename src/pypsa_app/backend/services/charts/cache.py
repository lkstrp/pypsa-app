"""The chart and table render cache, an in-process LRU in front of the Redis layer.

The key holds the engine salt, the project and the bound version, so neither a source
change nor a reconverted record or changed file ever serves an old payload, and no
project reads the entry of another.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections import OrderedDict
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from pypsa_app.backend.cache import get_cache_service
from pypsa_app.backend.process_state import Holder
from pypsa_app.backend.services.charts.pinned import draw_pinned
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from pypsa_app.backend.services.charts.bound import Bound

__all__ = ["ENGINE_SALT", "cache_key", "cached_payload"]

# Bump whenever a source changes its payload, so old cached renders are not served.
ENGINE_SALT = "18"

_MAX_ENTRIES = 256


def cache_key(
    project_id: str, definition_dump: Mapping[str, Any], version: str, prefix: str
) -> str:
    """Return a stable key over the salt, project, definition, bound version and tiles.

    The tiles are the tile build a map's ground is read from.
    """
    payload = [
        ENGINE_SALT,
        project_id,
        definition_dump,
        version,
        settings.app.osm_tiles_url,
    ]
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return f"{prefix}:{digest}"


class _Lru:
    """Thread-safe in-process LRU over rendered payloads."""

    def __init__(self, max_size: int) -> None:
        self._max_size = max_size
        self._store: OrderedDict[str, BaseModel] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: str) -> BaseModel | None:
        with self._lock:
            if key not in self._store:
                return None
            self._store.move_to_end(key)
            return self._store[key]

    def set(self, key: str, value: BaseModel) -> None:
        with self._lock:
            self._store[key] = value
            self._store.move_to_end(key)
            if len(self._store) > self._max_size:
                self._store.popitem(last=False)


lru: Holder[_Lru] = Holder(lambda: _Lru(max_size=_MAX_ENTRIES))


def cached_payload[P: BaseModel](
    definition_dump: Mapping[str, Any],
    bound: Bound,
    draw: Callable[[Bound], P],
    keep: Callable[[P], bool] = lambda _: True,
    *,
    model: type[P],
    prefix: str,
) -> P:
    """Return `draw`'s payload over `bound`, cached by `cache_key`.

    It is stored only if `keep` allows it and it was drawn from what `bound` names.
    """
    key = cache_key(bound.project_id, definition_dump, bound.version, prefix)
    local = lru.current()

    hit = local.get(key)
    if isinstance(hit, model):
        return hit

    cached = get_cache_service().get(key)
    if cached is not None:
        payload = model.model_validate(cached)
        local.set(key, payload)
        return payload

    payload, named = draw_pinned(bound, draw)
    if not (named and keep(payload)):
        return payload
    local.set(key, payload)
    get_cache_service().set(
        key, payload.model_dump(mode="json"), ttl=settings.infra.chart_cache_ttl
    )
    return payload
