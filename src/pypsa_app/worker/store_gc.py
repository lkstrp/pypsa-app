"""The store collector's tick phase: retention, the cache cap, then the collector."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from pypsa_app.backend.bucket import bucket
from pypsa_app.backend.database import SweepLock, new_session
from pypsa_app.backend.models import utcnow
from pypsa_app.backend.services.store import apply_cache_cap, apply_retention, collect
from pypsa_app.backend.services.store.gc import (
    CapResult,
    CollectResult,
    RetentionResult,
)
from pypsa_app.backend.settings import current
from pypsa_app.worker.pacing import STORE_GC_STATE, paced_pass

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class StoreGcResult:
    """What one pass did, all zeros when it was gated or lost the lock."""

    retention: RetentionResult = field(default_factory=RetentionResult)
    cap: CapResult = field(default_factory=CapResult)
    collected: CollectResult = field(default_factory=CollectResult)
    ran: bool = False


def store_gc() -> StoreGcResult:
    """Run one pass at most every ``store_gc_interval_seconds``, bucket permitting.

    Pacing is `paced_pass`: a second instance skips the pass instead of repeating it.
    """
    settings = current()
    store = bucket()
    if not settings.store_bucket_enabled or store is None:
        return StoreGcResult()
    with paced_pass(
        SweepLock.STORE_GC, STORE_GC_STATE, settings.store_gc_interval_seconds
    ) as go:
        if not go:
            return StoreGcResult()
        with new_session() as db:
            retention = apply_retention(db, utcnow())
        with new_session() as db:
            cap = apply_cache_cap(db)
        with new_session() as db:
            collected = collect(db, store, utcnow())
    result = StoreGcResult(retention, cap, collected, ran=True)
    logger.info(
        "Store collector: %d snapshot(s) dropped, %d cache pointer(s) evicted, "
        "%d blob(s) deleted, %d newly unreachable, %d spared",
        retention.snapshots,
        cap.pointers,
        collected.deleted,
        collected.candidates,
        collected.revived,
    )
    return result


__all__ = ["StoreGcResult", "store_gc"]
