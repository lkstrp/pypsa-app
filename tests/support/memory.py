"""A limit on the memory a block of code may allocate."""

from __future__ import annotations

import tracemalloc
from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator


@contextmanager
def memory_limit(megabytes: int) -> Iterator[None]:
    """Fail when the block's peak of Python allocations reaches the limit.

    Tracing slows the block down, so time it in a separate run.
    """
    tracemalloc.start()
    try:
        yield
        _size, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < megabytes * 1024 * 1024, f"{peak / 1024 / 1024:.0f} MB"
