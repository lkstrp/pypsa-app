"""Fetch the graph definitions that spans name and the store lacks."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

import httpx

from console.client import AppError
from console.store.graphs import GraphDefinition

if TYPE_CHECKING:
    from collections.abc import Callable

    from console.client import AppClient
    from console.store.graphs import GraphStore

logger = logging.getLogger(__name__)

_FORBIDDEN = 403


class DefinitionFetcher:
    """One fetch at a time of the loaded definition, a failure left to a later span."""

    def __init__(self, graphs: GraphStore, client: Callable[[], AppClient]) -> None:
        self._graphs = graphs
        self._client = client
        self.task: asyncio.Task[None] | None = None

    def start(self, wanted: set[str], now_ns: int) -> None:
        """Fetch for the `wanted` hashes, seen at `now_ns`, unless a fetch runs."""
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self._fetch(wanted, now_ns))

    async def aclose(self) -> None:
        """Cancel a running fetch."""
        if self.task is not None:
            self.task.cancel()
            # Unlike awaiting the task, this does not raise its error.
            await asyncio.wait({self.task})

    async def _fetch(self, wanted: set[str], now_ns: int) -> None:
        try:
            body = await self._client().graph_definition()
            definition = GraphDefinition.model_validate(body)
        except (AppError, httpx.HTTPError, ValueError) as exc:
            reason = str(exc)
            if isinstance(exc, AppError) and exc.status == _FORBIDDEN:
                reason = f"the console's app user lacks admin rights ({exc})"
            logger.warning(
                "graph definition fetch for %s failed: %s",
                ", ".join(sorted(wanted)),
                reason,
            )
            return
        await asyncio.to_thread(self._graphs.put, definition, now_ns)
        if missed := wanted - {definition.hash}:
            logger.warning(
                "graph definition fetch for %s failed: the app serves %s",
                ", ".join(sorted(missed)),
                definition.hash,
            )
