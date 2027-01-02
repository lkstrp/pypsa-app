"""Awaiting what must not be left half done."""

import asyncio
from typing import Any

import anyio


async def see_out(future: asyncio.Future[Any]) -> asyncio.CancelledError | None:
    """Wait for the end of `future`, returning a cancel that landed meanwhile.

    The caller raises that cancel once it has acted on the result.
    """
    cancelled = None
    # The anyio shield keeps a cancelled scope from spinning this loop.
    with anyio.CancelScope(shield=True):
        while not future.done():
            try:
                await asyncio.wait([future])
            except asyncio.CancelledError as exc:
                cancelled = exc
    return cancelled
