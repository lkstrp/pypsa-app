"""Hold a thread pool's calls back until the queued ones are cancelled."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from types import ModuleType

    import pytest


def gate_until_cancelled(
    monkeypatch: pytest.MonkeyPatch, module: ModuleType
) -> threading.Event:
    """Return an event set when a pool of `module` has dropped its queued calls."""
    cancelled = threading.Event()

    class Pool(ThreadPoolExecutor):
        def shutdown(
            self,
            wait: bool = True,  # noqa: FBT001, FBT002 the stdlib signature
            *,
            cancel_futures: bool = False,
        ) -> None:
            super().shutdown(wait=False, cancel_futures=cancel_futures)
            if cancel_futures:
                cancelled.set()
            super().shutdown(wait=wait)

    monkeypatch.setattr(module, "ThreadPoolExecutor", Pool)
    return cancelled
