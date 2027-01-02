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

    The pass must use sessions of its own. The time is committed before it starts,
    so a pass that raises or is killed still waits out the interval.
    """
    with new_session() as lock_db:
        # The lock session never commits, which would release the lock.
        yield try_advisory_xact_lock(lock_db, lock) and _stamp(state_id, interval)


def _stamp(state_id: int, interval: int) -> bool:
    """Commit now as the last pass, unless that is under `interval` seconds ago."""
    with new_session() as db:
        now = utcnow()
        state = db.get(StoreGcState, state_id)
        if state is None:
            state = StoreGcState(id=state_id)
            db.add(state)
        elif (
            state.last_pass_at is not None
            and (now - state.last_pass_at).total_seconds() < interval
        ):
            return False
        state.last_pass_at = now
        db.commit()
    return True


__all__ = ["SITE_SWEEP_STATE", "STORE_GC_STATE", "paced_pass"]
