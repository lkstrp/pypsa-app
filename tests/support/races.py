"""Hold racing sessions together, so a missing lock shows up as a lost race."""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING

from sqlalchemy import event

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session


def meet_at_the_flush(session: Session, barrier: threading.Barrier) -> None:
    """Make ``session`` wait at each flush until the others reach theirs.

    With the lock under test in place they never meet, so the wait gives up.
    """

    def _wait(*_: object) -> None:
        try:
            barrier.wait(timeout=2)
        except threading.BrokenBarrierError:
            pass

    event.listen(session, "before_flush", _wait)


def at_the_first_rollback(session: Session, act: Callable[[], object]) -> None:
    """Run ``act`` once, at the first rollback of ``session``.

    The account services roll back once they have hashed the password, right
    before they take the write lock.
    """
    ran: list[bool] = []

    def _once(_: Session) -> None:
        if not ran:
            ran.append(True)
            act()

    event.listen(session, "after_rollback", _once)
