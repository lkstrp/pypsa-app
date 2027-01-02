"""The CPU cost of a call, for tests that bound a worst case."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable


def best_cpu_ms(call: Callable[[], object], repeat: int = 3) -> float:
    """Return the lowest CPU time of `repeat` calls, in milliseconds.

    The time of this thread alone, so a loaded host does not fail the test.
    """
    costs = []
    for _ in range(repeat):
        start = time.thread_time()
        call()
        costs.append(time.thread_time() - start)
    return min(costs) * 1000
