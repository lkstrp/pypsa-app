"""`Executor` fakes: one that records every `Call`, one that raises a given error
(and its always-busy specialisation), one that holds a VM cap slot per call."""

from __future__ import annotations

import asyncio
import uuid
from typing import TYPE_CHECKING, Any

from runner._errors import VmBusyError
from runner.calls._call import Call, ExecResult, JobClass

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable, Sequence


class RecordingExecutor:
    """Records each `Call` whole, then streams `lines` and `result`.

    `on_run` fires when a call arrives, before the optional `delay` sleep.
    The default result is a clean exit 0.
    """

    pixi = "pixi"

    def __init__(
        self,
        *,
        result: ExecResult | None = None,
        lines: Sequence[str] = (),
        delay: float = 0.0,
        on_run: Callable[[], None] | None = None,
        vm_cpus: int = 0,
    ) -> None:
        self._vm_cpus = vm_cpus
        self.calls: list[Call] = []
        self.result = result or ExecResult(
            stdout="", stderr="", exit_code=0, truncated=False, timed_out=False
        )
        self.lines = list(lines)
        self.delay = delay
        self.on_run = on_run

    def vm_cpus(self, job: JobClass) -> int:
        return self._vm_cpus

    async def stream(self, call: Call) -> AsyncGenerator[str | ExecResult]:
        self.calls.append(call)
        if self.on_run:
            self.on_run()
        if self.delay:
            await asyncio.sleep(self.delay)
        for line in self.lines:
            yield line
        yield self.result


class RaisingExecutor:
    """Raises `exc` on every call, before streaming anything.

    `on_run` fires when a call arrives, before the raise.
    """

    pixi = "pixi"

    def __init__(
        self,
        exc: Exception,
        *,
        vm_cpus: int = 0,
        on_run: Callable[[], None] | None = None,
    ) -> None:
        self.exc = exc
        self.on_run = on_run
        self._vm_cpus = vm_cpus

    def vm_cpus(self, job: JobClass) -> int:
        return self._vm_cpus

    async def stream(self, call: Call) -> AsyncGenerator[str | ExecResult]:
        if self.on_run:
            self.on_run()
        raise self.exc
        yield


class BusyExecutor(RaisingExecutor):
    """Always raises VmBusyError, simulating admission exhaustion."""

    def __init__(self, *, vm_cpus: int = 0) -> None:
        msg = "no VM slot available, try again shortly"
        super().__init__(VmBusyError(msg), vm_cpus=vm_cpus)


class HoldingExecutor:
    """Holds one `cap` slot for `hold` seconds per call, like a VM-backed executor."""

    pixi = "pixi"

    def __init__(self, cap: Any, hold: float, *, vm_cpus: int = 0) -> None:
        self.cap = cap
        self.hold = hold
        self._vm_cpus = vm_cpus

    def vm_cpus(self, job: JobClass) -> int:
        return self._vm_cpus

    async def stream(self, call: Call) -> AsyncGenerator[str | ExecResult]:
        name = f"call-{uuid.uuid4().hex[:8]}"
        await self.cap.reserve(name, wait=self.cap.busy_wait, busy=VmBusyError)
        try:
            await asyncio.sleep(self.hold)
        finally:
            self.cap.release(name)
        yield ExecResult(
            stdout="", stderr="", exit_code=0, truncated=False, timed_out=False
        )
