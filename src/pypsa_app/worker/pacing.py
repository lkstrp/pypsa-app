"""Interval pacing shared by the worker's gated tick phases."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

from pypsa_app.backend.database import SweepLock, new_session, try_advisory_xact_lock
from pypsa_app.backend.models import StoreGcState, utcnow

if TYPE_CHECKING:
    from collections.abc import Generator

STORE_GC_STATE = 1
SITE_SWEEP_STATE = 2


@contextmanager
def paced_pass(lock: SweepLock, state_id: int, interval: int) -> Generator[bool]:
    """Yield whether the lock was won and `interval` seconds passed since the last pass.

    The pass must use sessions of its own. The time is stamped even when the pass
    raises, and written last so SQLite has no writer open while the pass commits.
    """
    with new_session() as lock_db:
        if not try_advisory_xact_lock(lock_db, lock):
            yield False
            return
        started = utcnow()
        state = lock_db.get(StoreGcState, state_id)
        if (
            state is not None
            and state.last_pass_at is not None
            and (started - state.last_pass_at).total_seconds() < interval
        ):
            yield False
            return
        if state is None:
            state = StoreGcState(id=state_id)
            lock_db.add(state)
        try:
            yield True
        finally:
            state.last_pass_at = started
            lock_db.commit()


__all__ = ["SITE_SWEEP_STATE", "STORE_GC_STATE", "paced_pass"]
