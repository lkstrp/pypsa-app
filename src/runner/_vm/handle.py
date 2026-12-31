"""`Vm` and `VmExec`, the handles `VmHost` hands out.

A created `Vm` owns its `VmCap` slot and shadow scratch root, released by
`destroy` (the slot also by `detach`). A `Vm` from `VmHost.get` or
`VmHost.attached` holds neither and refuses exec, shell and detach.

The SDK starts a stopped VM on any command, so a command checks for `RUNNING` and
starts under a lock per VM name, which a stop, kill or destroy takes too.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
from typing import TYPE_CHECKING, Any

from microsandbox import (
    ExecTimeoutError,
    SandboxNotFoundError,
    SandboxNotRunningError,
    SandboxStatus,
)

from runner._vm.mounts import STOP_TIMEOUT

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable
    from pathlib import Path

    from microsandbox import ExecEvent, ExecHandle, Sandbox

    from runner._vm.host import VmCap

logger = logging.getLogger(__name__)

LIVE_STATUSES = (SandboxStatus.STARTING, SandboxStatus.RUNNING)


async def remove_shadow_root(shadow_root: Path | None, vm_name: str) -> None:
    """Remove a VM's shadow scratch root, logging an `OSError` at WARNING."""
    if shadow_root is None:
        return
    try:
        await asyncio.to_thread(shutil.rmtree, shadow_root)
    except OSError:
        logger.warning(
            "failed to remove VM shadow scratch",
            exc_info=True,
            extra={"vm": vm_name},
        )


class VmExec:
    """One exec inside a `Vm`: its event stream and a kill."""

    def __init__(self, handle: ExecHandle) -> None:
        self._handle = handle

    def __aiter__(self) -> AsyncIterator[ExecEvent]:
        return self._handle.__aiter__()

    async def kill(self) -> None:
        """Kill the exec, `MicrosandboxError` propagating."""
        await self._handle.kill()


class Vm:
    """One microVM, over the SDK `Sandbox` that was created or looked up."""

    def __init__(
        self,
        sandbox: Sandbox,
        *,
        labels: dict[str, str],
        workdir: str | None,
        lock: asyncio.Lock,
        created: bool = False,
        cap: VmCap | None = None,
        shadow_root: Path | None = None,
    ) -> None:
        self.name = sandbox.name
        self.labels = labels
        self.workdir = workdir
        self.shadow_root = shadow_root
        # The loop time the slot was reserved and the boot began, for metering.
        self.boot_started: float | None = None
        self._sandbox = sandbox
        self._lock = lock
        self._created = created
        self._cap = cap
        self._holds_slot = created and cap is not None
        self._stopped = False

    async def status(self) -> SandboxStatus:
        """Return the SDK's live status.

        It is `STOPPED` after this `Vm`'s own stop, kill or destroy, and for a VM
        the SDK no longer knows.
        """
        if self._stopped:
            return SandboxStatus.STOPPED
        try:
            return await self._sandbox.status()
        except SandboxNotFoundError:
            return SandboxStatus.STOPPED

    async def live(self) -> bool:
        """Whether the VM is `STARTING` or `RUNNING`."""
        return await self.status() in LIVE_STATUSES

    def _require_created(self) -> None:
        if not self._created:
            msg = (
                f"VM {self.name!r} was looked up, not created by this handle: "
                "only the creator may exec, shell or detach"
            )
            raise TypeError(msg)

    async def _start_command(
        self,
        start: Callable[..., Awaitable[ExecHandle]],
        *args: Any,
        **kwargs: Any,
    ) -> ExecHandle:
        """Call the SDK's `start`, `SandboxNotRunningError` unless the VM is running."""
        self._require_created()
        async with self._lock:
            status = await self.status()
            if status is not SandboxStatus.RUNNING:
                msg = f"VM {self.name!r} is {status.value}, not running"
                raise SandboxNotRunningError(msg)
            return await start(*args, **kwargs)

    def _release_slot(self) -> None:
        if self._holds_slot and self._cap is not None:
            self._holds_slot = False
            self._cap.release(self.name)

    async def exec_stream(
        self,
        cmd: str,
        args: list[str],
        *,
        cwd: str,
        timeout: float,  # noqa: ASYNC109 asyncio, not trio/anyio
    ) -> VmExec:
        """Start `cmd` in the guest, `MicrosandboxError` propagating."""
        handle = await self._start_command(
            self._sandbox.exec_stream, cmd, args, cwd=cwd, timeout=timeout
        )
        return VmExec(handle)

    async def shell(
        self,
        script: str,
        *,
        cwd: str,
        timeout: float,  # noqa: ASYNC109 asyncio, not trio/anyio
    ) -> None:
        """Run `script` in the guest shell to completion.

        Past `timeout` it raises `ExecTimeoutError`. Only its start holds the lock,
        so a long script cannot delay a stop.
        """
        handle = await self._start_command(
            self._sandbox.shell_stream, script, cwd=cwd, timeout=timeout
        )
        try:
            # The SDK's stream timeout only runs once the guest confirms the start.
            async with asyncio.timeout(timeout):
                await handle.collect()
        except TimeoutError as e:
            msg = f"the script in VM {self.name!r} did not end within {timeout}s"
            raise ExecTimeoutError(msg) from e

    async def detach(self) -> None:
        """Let the VM outlive this process.

        Its slot is released, since `live_vm_names` now counts it.
        """
        self._require_created()
        await self._sandbox.detach()
        self._release_slot()

    async def stop(self, timeout: float) -> None:  # noqa: ASYNC109 asyncio, not trio/anyio
        """Stop the VM gracefully, `StopTimeoutError` when it will not."""
        async with self._lock:
            await self._sandbox.stop(timeout=timeout)
            self._stopped = True

    async def kill(self, timeout: float) -> None:  # noqa: ASYNC109 asyncio, not trio/anyio
        """Kill the VM."""
        async with self._lock:
            await self._sandbox.kill(timeout=timeout)
            self._stopped = True

    async def destroy(self, *, force: bool) -> None:
        """Destroy the VM, then release its slot and remove its shadow root.

        Both happen even if the SDK call raised.
        """
        try:
            async with self._lock:
                await self._sandbox.destroy(force=force, timeout=STOP_TIMEOUT)
                self._stopped = True
        finally:
            self._release_slot()
            shadow_root, self.shadow_root = self.shadow_root, None
            await remove_shadow_root(shadow_root, self.name)
