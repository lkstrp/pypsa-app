"""Run out a polling wait without waiting for it."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import pytest


def skip_sleeps(monkeypatch: pytest.MonkeyPatch) -> None:
    """Have `time.sleep` move `time.monotonic` forward instead of sleeping."""
    clock = time.monotonic
    skipped = 0.0

    def sleep(seconds: float) -> None:
        nonlocal skipped
        skipped += seconds

    monkeypatch.setattr(time, "sleep", sleep)
    monkeypatch.setattr(time, "monotonic", lambda: clock() + skipped)
