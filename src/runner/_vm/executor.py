"""The microVM call runtime: `ExecRuntime` and `Executor` over a `VmHost`.

A call VM is one ephemeral microVM booted for one call, labelled `kind=call`,
holding a `VmCap` slot until the call ends and destroys it. `tool` calls have
no network and the image's baked `/opt/tools` env on PATH, `dryrun` has the
PUBLIC network profile and the shared pixi env store read-only, `install` has
the PUBLIC profile and only the pixi root read-write. `MicroVMExecutor.stream` is
the one call path, under the mount table of `runner._vm.mounts.call_volumes`. A
call's `stdin` goes through the VM-private app-dir shadow, never the project.
"""

import asyncio
import contextlib
import logging
import shlex
import tempfile
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from microsandbox import MicrosandboxError, SandboxNotFoundError

from runner._checkpoint import checkpoint
from runner._control import APP_DIR
from runner._errors import VmBusyError, VmStartError
from runner._vm.handle import Vm, VmExec, remove_shadow_root
from runner._vm.host import KIND_CALL, LABEL_KIND, VmHost
from runner._vm.mounts import call_volumes, make_app_dir_shadow
from runner._vm.spec import vm_spec
from runner._vm.stream import (
    StreamOutcome,
    cancel_pump,
    kill_after_truncation,
    pump_events,
    stream_events,
    stream_events_bounded,
)
from runner._vm.views import build_views
from runner.calls import (
    LEASES,
    Call,
    CallSurface,
    EnvStore,
    ExecResult,
    JobClass,
    MountPolicy,
    Runtime,
    RuntimeHealth,
    WorkdirLocks,
    decode_capped,
    see_out,
)

logger = logging.getLogger(__name__)


class MicroVMRuntime:
    """The `microvm` runtime over a started `VmHost`."""

    name: Runtime = "microvm"

    def __init__(self, host: VmHost) -> None:
        self.host = host
        self._locks = WorkdirLocks()
        self._surface: CallSurface | None = None

    async def start(self) -> None:
        """Do nothing: the host owns the image and was started first."""

    async def stop(self) -> None:
        """Do nothing: every call VM destroys itself at the end of its call."""

    def health(self) -> RuntimeHealth:
        health = self.host.health()
        return RuntimeHealth(
            runtime="microvm",
            image_digest=health.image_digest,
            kvm_available=health.kvm_available,
        )

    def surface(self) -> CallSurface:
        """Return the call executor and shared env store.

        They are over this host and its locks.
        """
        if self._surface is None:
            self._surface = CallSurface(
                executor=MicroVMExecutor(self.host, self._locks),
                envs=EnvStore(
                    self.host.pixi,
                    MicroVMExecutor(self.host, self._locks),
                    "pixi",
                    self.host.settings.install_timeout,
                ),
            )
        return self._surface


# The guest's own exec timeout is only a backstop past the host deadline. Its timer
# starts before ours, so at the same value it ends an overrun exec as a plain FAILED
# event and the call is never reported as timed out.
_GUEST_TIMEOUT_SLACK = 10
# The SDK ends a call VM itself this long past the call's timeout.
_VM_OVERRUN = 30
# Between two tries to destroy a VM that may still write.
_DESTROY_PAUSE = 1.0

# a `stdin` call's script, under the app-dir shadow the guest sees at `<cwd>/.pypsa-app`
_STDIN_FILE = ".stdin"


def _put_stdin(shadow_root: Path, stdin: str) -> None:
    """Write a call's script into the VM-private app-dir shadow."""
    with (make_app_dir_shadow(shadow_root) / _STDIN_FILE).open(
        "w", encoding="utf-8"
    ) as handle:
        handle.write(stdin)


@dataclass
class _VmSpan:
    """What a call's VM cost: its class cpus, and the seconds once it is destroyed."""

    cpus: int = 0
    seconds: float = 0.0


def _start_failed(error: MicrosandboxError) -> ExecResult:
    """Return the result reported when the VM booted but its command would not start."""
    return ExecResult(
        stdout="",
        stderr=f"The command could not be started in the VM: {type(error).__name__}",
        exit_code=-1,
        truncated=False,
        timed_out=False,
    )


class MicroVMExecutor:
    """One ephemeral libkrun microVM per call, labelled `kind=call`."""

    # The guest PATH carries the pixi env.
    pixi = "pixi"

    def __init__(
        self,
        host: VmHost,
        locks: WorkdirLocks,
    ) -> None:
        self._host = host
        self._locks = locks

    def vm_cpus(self, job: JobClass) -> int:
        return self._host.call_cpus().get(job, 0)

    @contextlib.asynccontextmanager
    async def _call_vm(
        self,
        job: JobClass,
        cwd: Path,
        policy: MountPolicy,
        timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
        name: str,
        stdin: str | None,
    ) -> AsyncGenerator[tuple[Vm, _VmSpan]]:
        """Boot the call's VM and destroy it on exit.

        A boot failure is a `VmStartError`. The slot and the shadow scratch belong to
        the `Vm`, so `destroy` releases both. The span's `seconds` is set once the VM
        is destroyed, from the slot reservation (boot start) on, so the wait for a
        slot is not counted.

        A VM that can write the workdir and is not destroyed keeps the block open until
        it is, or until its `max_duration` has passed, so the call never ends before it.
        """
        host = self._host
        span = _VmSpan(
            cpus=vm_spec(host.settings, job, host.image, max_vms=host.cap.max_vms).cpus
        )
        shadow_root = Path(tempfile.mkdtemp(prefix="pypsa-app-shadow-"))
        try:
            views = None
            if job == "tool":
                views = await asyncio.to_thread(build_views, cwd, host.view_roots)
            mounts = call_volumes(
                job,
                cwd,
                shadow_root,
                pixi=host.pixi,
                settings=host.settings,
                policy=policy,
                views=views,
            )
            checkpoint("runner.vm.mounts_built")
            if stdin is not None:
                await asyncio.to_thread(_put_stdin, shadow_root, stdin)
        except BaseException:
            await remove_shadow_root(shadow_root, name)
            raise
        loop = asyncio.get_running_loop()
        requested = loop.time()
        try:
            vm = await host.create(
                name,
                job,
                workdir=str(cwd),
                mounts=mounts,
                ephemeral=True,
                detached=False,
                labels={LABEL_KIND: KIND_CALL},
                max_duration=timeout + _VM_OVERRUN,
                shadow_root=shadow_root,
                busy=VmBusyError,
                wait=host.cap.busy_wait,
            )
        except MicrosandboxError:
            logger.warning("VM failed to start", exc_info=True, extra={"vm": name})
            msg = "The VM failed to start"
            raise VmStartError(msg) from None
        lives_until = loop.time() + (
            0 if policy.workdir_readonly else timeout + _VM_OVERRUN
        )
        logger.info(
            "VM booted",
            extra={"vm": name, "boot_seconds": round(loop.time() - requested, 3)},
        )
        try:
            yield vm, span
        finally:
            # A dropped request cancels every await of its teardown, this one included.
            ending = asyncio.ensure_future(self._tear_down(vm, span, lives_until))
            cancelled = await see_out(ending)
            ending.result()
            if cancelled is not None:
                raise cancelled

    async def _tear_down(self, vm: Vm, span: _VmSpan, lives_until: float) -> None:
        """Destroy `vm`, trying again until `lives_until` when the SDK fails to."""
        loop = asyncio.get_running_loop()
        gone = await self._destroyed(vm)
        assert vm.boot_started is not None  # noqa: S101 set by `host.create`
        span.seconds = loop.time() - vm.boot_started
        while not gone and loop.time() < lives_until:
            await asyncio.sleep(_DESTROY_PAUSE)
            gone = await self._destroyed(vm)

    async def _destroyed(self, vm: Vm) -> bool:
        """Try to destroy `vm`, returning whether it is gone."""
        try:
            await vm.destroy(force=True)
        except SandboxNotFoundError:
            return True
        except MicrosandboxError:
            logger.warning("failed to destroy VM", exc_info=True, extra={"vm": vm.name})
            return False
        return True

    async def _start_exec(self, vm: Vm, call: Call) -> VmExec | ExecResult:
        """Start `call`'s command in `vm`, or the result for a start failure."""
        argv = call.argv
        if call.stdin is not None:
            guest_path = call.cwd / APP_DIR / _STDIN_FILE
            argv = [
                "/bin/sh",
                "-c",
                f'exec "$0" "$@" < {shlex.quote(str(guest_path))}',
                *argv,
            ]
        try:
            return await vm.exec_stream(
                argv[0],
                argv[1:],
                cwd=str(call.cwd),
                timeout=call.timeout + _GUEST_TIMEOUT_SLACK,
            )
        except MicrosandboxError as e:
            logger.warning(
                "VM exec failed to start", exc_info=True, extra={"vm": vm.name}
            )
            return _start_failed(e)

    async def stream(self, call: Call) -> AsyncGenerator[str | ExecResult]:
        """Yield each stdout line, then one terminal `ExecResult`.

        Raises `ValueError` before anything boots for a `run` job, which is the
        run transport's, and for `stdin` under `install`, which mounts no workdir.
        """
        if call.job == "run":
            msg = "the run job class is not a per-call class"
            raise ValueError(msg)
        if call.stdin is not None and call.job == "install":
            msg = "an install call mounts no workdir to carry stdin"
            raise ValueError(msg)
        resolved = call.model_copy(update={"cwd": call.cwd.resolve()})
        gen = self._stream_call(resolved)
        # `async for` alone never closes an abandoned generator, leaving the VM
        # undestroyed.
        async with contextlib.aclosing(gen):
            async for item in gen:
                yield item

    async def _stream_call(self, call: Call) -> AsyncGenerator[str | ExecResult]:
        pump: asyncio.Task[None] | None = None
        stderr_buf = bytearray()
        outcome = StreamOutcome()
        output_cap, timeout = call.output_cap, call.timeout
        # Held, not yielded, so the VM is destroyed before the consumer sees the result.
        start_failure: ExecResult | None = None

        # Lock first, so a queued call holds no VM slot while idle.
        async with (
            LEASES.call(call.cwd),
            self._locks.lock(call.cwd),
            self._call_vm(
                call.job,
                call.cwd,
                call.policy,
                timeout,
                f"{call.job}-{uuid4().hex[:12]}",
                call.stdin,
            ) as (vm, span),
        ):
            try:
                started = await self._start_exec(vm, call)
                if isinstance(started, ExecResult):
                    start_failure = started
                else:
                    events = stream_events(
                        started,
                        output_cap,
                        stderr_buf,
                        outcome,
                        drop_past_cap=call.drop_past_cap,
                    )
                    queue: asyncio.Queue[str | None] = asyncio.Queue()
                    pump = asyncio.create_task(
                        pump_events(events, queue, outcome, started, vm.name)
                    )
                    async for line in stream_events_bounded(
                        queue, started, outcome, timeout, vm.name
                    ):
                        yield line

                    # Only an oversized single line is still unkilled here.
                    if outcome.truncated and not outcome.killed:
                        await kill_after_truncation(
                            started,
                            vm.name,
                            "failed to kill VM exec after an oversized output line",
                        )
            finally:
                if pump is not None:
                    await cancel_pump(pump)

        metering = {"vm_seconds": span.seconds, "vm_cpus": span.cpus}
        if start_failure is not None:
            yield start_failure.model_copy(update=metering)
            return

        stderr, stderr_truncated = decode_capped(stderr_buf, output_cap)
        yield ExecResult(
            stdout="",
            stderr=stderr,
            exit_code=(
                -1 if (outcome.timed_out or outcome.truncated) else outcome.exit_code
            ),
            truncated=outcome.truncated or stderr_truncated,
            timed_out=outcome.timed_out,
            line_truncated=outcome.truncated,
            **metering,
        )
