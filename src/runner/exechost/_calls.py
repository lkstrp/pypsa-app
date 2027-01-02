"""The calls a host runs, so a client can wait for the end of one it dropped."""

import asyncio
import contextlib
from collections import deque
from collections.abc import AsyncGenerator

from runner._errors import ExecutorError
from runner.calls import ExecResult

_ENDED_KEPT = 1024
_ENDED = "the client ended this call before it started"


class RunningCalls:
    """Running calls by the id their client gave them."""

    def __init__(self) -> None:
        self._running: dict[str, asyncio.Event] = {}
        # A dropped request can still be on its way in when its end is asked for.
        self._ended: deque[str] = deque(maxlen=_ENDED_KEPT)

    async def track(
        self, call_id: str, items: AsyncGenerator[str | ExecResult]
    ) -> AsyncGenerator[str | ExecResult]:
        """Yield `items`, the call counting as running until they are closed."""
        if call_id in self._ended:
            raise ExecutorError(_ENDED)
        gone = self._running[call_id] = asyncio.Event()
        try:
            async with contextlib.aclosing(items):
                async for item in items:
                    yield item
        finally:
            del self._running[call_id]
            gone.set()

    async def wait_ended(self, call_id: str) -> None:
        """Return once the call is torn down, and refuse one that did not start."""
        gone = self._running.get(call_id)
        if gone is None:
            self._ended.append(call_id)
            return
        await gone.wait()
