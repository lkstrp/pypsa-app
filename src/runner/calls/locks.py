"""The per-host table of workdir locks."""

import asyncio
import contextlib
import threading
from collections.abc import AsyncIterator
from pathlib import Path


class WorkdirLocks:
    """One call per project directory per host, beside the VM cap.

    The microVM executor takes it before a VM slot.
    """

    def __init__(self) -> None:
        self._locks: dict[Path, asyncio.Lock] = {}

    def lock(self, cwd: Path) -> asyncio.Lock:
        """The lock for `cwd` as given; callers pass the resolved path."""
        return self._locks.setdefault(cwd, asyncio.Lock())


class WorkdirLeases:
    """Which workdirs a call is using or the exec-host sweep is removing.

    A call holds a lease for its whole duration and the sweep takes the same lease
    around a removal, so the sweep skips a workdir a call holds (a lease covers
    everything below it) and a call meets a sweep-held lease by waiting. Calls are
    counted, as two executors may share a workdir. A `threading.Lock` guards the
    state, since the sweep runs on a worker thread and calls on the event loop.
    """

    _POLL_S = 0.01

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._calls: dict[Path, int] = {}
        self._removing: set[Path] = set()

    def try_remove(self, workdir: Path) -> bool:
        """Claim `workdir` for removal; False while a call runs in or below it."""
        with self._guard:
            if any(c == workdir or c.is_relative_to(workdir) for c in self._calls):
                return False
            if any(
                r == workdir or r.is_relative_to(workdir) or workdir.is_relative_to(r)
                for r in self._removing
            ):
                return False
            self._removing.add(workdir)
            return True

    def done_removing(self, workdir: Path) -> None:
        with self._guard:
            self._removing.discard(workdir)

    def _try_enter(self, cwd: Path) -> bool:
        with self._guard:
            if any(cwd == r or cwd.is_relative_to(r) for r in self._removing):
                return False
            self._calls[cwd] = self._calls.get(cwd, 0) + 1
            return True

    def _leave(self, cwd: Path) -> None:
        with self._guard:
            left = self._calls[cwd] - 1
            if left:
                self._calls[cwd] = left
            else:
                del self._calls[cwd]

    @contextlib.asynccontextmanager
    async def call(self, cwd: Path) -> AsyncIterator[None]:
        """Hold a lease on `cwd` (resolved) for a call, waiting out a removal."""
        # Polled: the sweep releases from a worker thread, which an Event cannot signal.
        while not self._try_enter(cwd):  # noqa: ASYNC110
            await asyncio.sleep(self._POLL_S)
        try:
            yield
        finally:
            self._leave(cwd)


# One per process, so the executors and the sweep need no shared argument.
LEASES = WorkdirLeases()
