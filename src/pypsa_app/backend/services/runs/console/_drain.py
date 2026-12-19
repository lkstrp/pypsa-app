"""Draining a compute backend's console or events tail."""

from __future__ import annotations

import itertools
from collections.abc import AsyncIterator, Awaitable, Callable

from runner import TailResponse

TAIL_LIMIT = 65536

ConsoleTail = Callable[[int, int], Awaitable[TailResponse]]
"""A backend tail bound to one run and stream, called as (offset, limit)."""


async def chunks(
    tail: ConsoleTail, offset: int, *, live_chunks: int | None
) -> AsyncIterator[TailResponse]:
    """Yield tail chunks from `offset` until one comes back short of the limit.

    Short is measured in bytes consumed (`next_offset - offset`), not
    `len(chunk.data)`, because decoded multi-byte UTF-8 can fill the limit with fewer
    characters. With `live_chunks` set, a job that has not exited stops after that
    many chunks so steady output cannot starve cancellation and metering.
    """
    for turn in itertools.count(1):
        chunk = await tail(offset, TAIL_LIMIT)
        yield chunk
        consumed = chunk.next_offset - offset
        offset = chunk.next_offset
        if consumed <= TAIL_LIMIT - 4 or (
            live_chunks is not None and not chunk.exited and turn >= live_chunks
        ):
            return


async def drain(
    tail: ConsoleTail, offset: int, *, live_chunks: int | None
) -> tuple[str, int]:
    """Join the `chunks` from `offset`, returning the text and the next offset."""
    parts: list[str] = []
    async for chunk in chunks(tail, offset, live_chunks=live_chunks):
        parts.append(chunk.data)
        offset = chunk.next_offset
    return "".join(parts), offset
