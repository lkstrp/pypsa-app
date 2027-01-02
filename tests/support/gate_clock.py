"""Make an open stream's access check due without waiting its interval out."""

from __future__ import annotations

import asyncio
import threading
import time
from typing import TYPE_CHECKING

from pypsa_app.backend.services.access import stream_gate

if TYPE_CHECKING:
    from collections.abc import Coroutine

    import pytest


class GateClock:
    """The real monotonic clock, plus the recheck intervals a test has skipped.

    It keeps running, as asyncio's timers read it too. A skip fires the pending ones
    early, so bound a read that spans one with `within`, not ``asyncio.wait_for``.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        real = time.monotonic
        self._ahead = 0.0
        monkeypatch.setattr(time, "monotonic", lambda: real() + self._ahead)

    def pass_recheck(self) -> None:
        """Make the next ask of every gate that exists by now run its check."""
        self._ahead += stream_gate.RECHECK_SECONDS + 1


def open_gate() -> stream_gate.StreamGate:
    """A gate that never refuses."""
    return stream_gate.StreamGate(lambda: True)


async def within[T](awaitable: Coroutine[object, object, T], seconds: float = 5) -> T:
    """``asyncio.wait_for`` on a timer thread, which no clock skip fires early."""
    loop = asyncio.get_running_loop()
    task = loop.create_task(awaitable)
    expired = threading.Event()

    def _expire() -> None:
        expired.set()
        loop.call_soon_threadsafe(task.cancel)

    timer = threading.Timer(seconds, _expire)
    timer.start()
    try:
        return await task
    except asyncio.CancelledError:
        if expired.is_set():
            msg = f"not done after {seconds}s"
            raise TimeoutError(msg) from None
        raise
    finally:
        timer.cancel()
