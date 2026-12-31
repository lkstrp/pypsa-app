"""A health probe that answers after a delay, returns a canned check or raises."""

from __future__ import annotations

import asyncio

from pypsa_app.backend.observability.health import Check, healthy


class FakeProbe:
    def __init__(
        self,
        name: str,
        check: Check | None = None,
        delay: float = 0.0,
        error: Exception | None = None,
    ) -> None:
        self.name = name
        self._check = check if check is not None else healthy()
        self._delay = delay
        self._error = error
        self.calls = 0
        self.started = asyncio.Event()

    async def check(self) -> Check:
        self.calls += 1
        self.started.set()
        await asyncio.sleep(self._delay)
        if self._error is not None:
            raise self._error
        return self._check
