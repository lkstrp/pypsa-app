"""Draining a compute backend's console or events tail."""

from __future__ import annotations

import itertools
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import aclosing
from dataclasses import dataclass

from runner import TailResponse

TAIL_LIMIT = 65536

ConsoleTail = Callable[[int, int], Awaitable[TailResponse]]
"""A backend tail bound to one run and stream, called as (offset, limit)."""


@dataclass(frozen=True)
class Batch:
    """What one `drain` read."""

    text: str
    next_offset: int
    ended: bool
    """The drain `reached_end`."""
    more: bool
    """The drain stopped at its chunk budget with output left to read."""


def reached_end(chunk: TailResponse) -> bool:
    """Whether `chunk` is the exited job's last: nothing follows."""
    return chunk.exited and not chunk.filled


async def chunks(
    tail: ConsoleTail, offset: int, *, live_chunks: int | None
) -> AsyncGenerator[TailResponse]:
    """Yield tail chunks from `offset` until one did not fill its limit.

    A chunk that consumed nothing ends them too. With `live_chunks` set, a job that
    has not exited stops after that many chunks so steady output cannot starve
    cancellation and metering.
    """
    for turn in itertools.count(1):
        chunk = await tail(offset, TAIL_LIMIT)
        yield chunk
        consumed = chunk.next_offset - offset
        offset = chunk.next_offset
        if (
            not chunk.filled
            or consumed == 0
            or (live_chunks is not None and not chunk.exited and turn >= live_chunks)
        ):
            return


async def drain(tail: ConsoleTail, offset: int, *, max_chunks: int) -> Batch:
    """Join the `chunks` from `offset`, reading at most `max_chunks` of them.

    A chunk over `TAIL_LIMIT`, an events line read whole, counts as the chunks it
    holds, so a batch holds at most `max_chunks * TAIL_LIMIT` bytes and one chunk.
    """
    parts: list[str] = []
    ended = more = False
    budget = max_chunks * TAIL_LIMIT
    # A generator left open at the `break` keeps its chunk until the event loop
    # gets a turn.
    async with aclosing(chunks(tail, offset, live_chunks=None)) as read:
        async for chunk in read:
            parts.append(chunk.data)
            consumed = chunk.next_offset - offset
            offset = chunk.next_offset
            ended = reached_end(chunk)
            budget -= max(consumed, TAIL_LIMIT)
            if budget <= 0:
                more = chunk.filled and consumed > 0
                break
    return Batch("".join(parts), offset, ended, more)
