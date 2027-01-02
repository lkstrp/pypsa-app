"""Run store transfers side by side."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping


def side_by_side(
    calls: Mapping[str, Callable[[], object]],
    jobs: int,
    progress: Callable[[int, int], None] | None,
) -> None:
    """Make every call, up to `jobs` at once, reporting `(done, total)`.

    The first error cancels the queued calls and is raised once those in flight
    have ended.
    """
    total = len(calls)
    if progress:
        progress(0, total)
    pool = ThreadPoolExecutor(max_workers=max(1, jobs))
    try:
        futures = [pool.submit(call) for call in calls.values()]
        for done, future in enumerate(as_completed(futures), 1):
            future.result()
            if progress:
                progress(done, total)
    finally:
        pool.shutdown(cancel_futures=True)
