"""A fake monotonic clock and a `Timing` built on it, for tests that must not sleep."""

from __future__ import annotations

import asyncio
from dataclasses import fields
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from pypsa_app.worker.timing import Timing

if TYPE_CHECKING:
    import pytest

# Held before any test patches `asyncio.sleep`, so `FakeClock.sleep` can still yield.
_real_sleep = asyncio.sleep


class FakeClock:
    """A monotonic and a wall clock moved together by `advance` and by every `sleep`."""

    def __init__(
        self,
        now: float = 0.0,
        wall: datetime = datetime(2026, 1, 1),  # noqa: DTZ001 naive UTC like the columns
    ) -> None:
        self.now = now
        self.wall = wall

    def wall_now(self) -> datetime:
        return self.wall

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        """Move the clock forward by ``seconds`` and yield to the loop once."""
        self.advance(seconds)
        await _real_sleep(0)

    def advance(self, seconds: float) -> None:
        self.now += seconds
        self.wall += timedelta(seconds=seconds)

    def install(self, monkeypatch: pytest.MonkeyPatch, module: str) -> None:
        """Run ``module``'s `time` on this clock, and `asyncio.sleep` too,
        process-wide for the test."""
        monkeypatch.setattr(f"{module}.asyncio.sleep", self.sleep)
        monkeypatch.setattr(f"{module}.time", self)


def fast_timing(clock: FakeClock | None = None, **overrides: object) -> Timing:
    """A `Timing` on ``clock`` with every interval 0.0 unless overridden.

    Counts such as `max_monitor_errors` and `segment_cut_timeout`, at zero a dropped
    cut, keep their real default.
    """
    clock = clock or FakeClock()
    values: dict[str, object] = {
        f.name: 0.0
        for f in fields(Timing)
        if f.type == "float" and f.name != "segment_cut_timeout"
    }
    values.update(monotonic=clock.monotonic, sleep=clock.sleep, now=clock.wall_now)
    values.update(overrides)
    return Timing(**values)
