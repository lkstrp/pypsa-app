"""Transport that runs each job's wrapper as a named, detached microVM.

`MicroVMTransport` inherits the host-side file operations from `LocalFiles`,
the run's control directory and workdir being bind-mounted at their real host
paths. It resolves a run to its VM (`run-<job_id>`) through a `VmHost` instead
of a host pid. `spawn_detached` boots the VM idle and daemonises the wrapper
with `setsid` in the guest, since a wrapper run as the VM's own detached main
command dies before its first line. The `VmCap` slot is held through
`vm.detach()`, so concurrent spawns cannot both pass `max_vms`.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import shlex
import shutil
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from microsandbox import (
    MicrosandboxError,
    SandboxAlreadyExistsError,
    SandboxNotFoundError,
    StopTimeoutError,
)

from runner import _control as control
from runner._errors import LaunchError, RunnerBusyError, TransportError
from runner._transports.local_files import LocalFiles
from runner._vm.host import (
    KIND_RUN,
    LABEL_JOB,
    LABEL_KIND,
    LABEL_WORKDIR,
    kvm_available,
)
from runner._vm.mounts import STOP_TIMEOUT, make_app_dir_shadow, run_volumes

if TYPE_CHECKING:
    from runner._config import RunnerConfig
    from runner._transport import VmHealth
    from runner._vm.handle import Vm
    from runner._vm.host import VmHost

logger = logging.getLogger(__name__)

_RUN_PREFIX = "run-"


def vm_name(job_id: str) -> str:
    """Return the VM a job runs in, prefixed so a listing can pick out runs."""
    return f"{_RUN_PREFIX}{job_id}"


def _shadow_root(job_id: str, workdir: str) -> Path:
    """Scratch that shadows this run's `.pypsa-app` mount inside the guest."""
    digest = hashlib.sha256(workdir.encode()).hexdigest()[:8]
    return Path(tempfile.gettempdir()) / "runner-shadow" / f"{job_id}-{digest}"


def _vm_workdir(vm: Vm) -> str | None:
    return vm.labels.get(LABEL_WORKDIR) or vm.workdir


def _launch_failed(
    exc: MicrosandboxError, job_id: str, event: str = "run VM failed to start"
) -> LaunchError:
    """Log `exc` against `job_id` and return the launch error the caller raises."""
    logger.warning(event, exc_info=exc, extra={"job_id": job_id})
    msg = "The run VM failed to start"
    return LaunchError(msg)


def _make_run_bind_dirs(shadow_root: Path, config: RunnerConfig) -> None:
    """Create the `.pypsa-app` shadow scratch and the site tier root.

    A bind needs them before boot.
    """
    make_app_dir_shadow(shadow_root)
    if config.site_tier is not None:
        Path(config.site_tier).mkdir(parents=True, exist_ok=True)


class MicroVMTransport(LocalFiles):
    """Runs each job in its own named, detached microVM."""

    def __init__(self, config: RunnerConfig, host: VmHost) -> None:
        super().__init__(config.launch_timeout)
        self._config = config
        self._host = host
        # `(job_id, workdir)` that `terminate` saw with no VM yet, so a cancel
        # mid-boot still wins.
        self._cancelled_during_launch: set[tuple[str, str]] = set()

    async def start(self) -> None:
        """Reconcile every VM this backend already owns.

        An error propagates as the boot refusal.
        """
        for vm in await self._host.attached(KIND_RUN):
            await self._reconcile(vm)

    def _job_and_workdir(self, vm: Vm) -> tuple[str, str]:
        job_id = vm.labels.get(LABEL_JOB)
        workdir = _vm_workdir(vm)
        if job_id is None:
            job_id = vm.name.removeprefix(_RUN_PREFIX)
        if workdir is None:
            msg = f"run VM {vm.name!r} has no workdir"
            raise LaunchError(msg)
        return job_id, workdir

    async def _reconcile(self, vm: Vm) -> None:
        """Destroy a dead VM and an orphan missing its `run.sh` marker.

        The rest are left running.
        """
        if not await vm.live():
            await vm.destroy(force=True)
            return
        job_id, workdir = self._job_and_workdir(vm)
        marker = control.control_file(workdir, job_id, control.RUN_SCRIPT)
        if not Path(marker).is_file():  # noqa: ASYNC240 single cheap local-FS stat
            # A stop that times out still proceeds to the forced destroy.
            with contextlib.suppress(StopTimeoutError):
                await vm.stop(STOP_TIMEOUT)
            await vm.destroy(force=True)
            return
        logger.info(
            "reattached run VM",
            extra={"job_id": job_id, "vm": vm.name},
        )

    async def stop(self) -> None:
        """Do nothing: detached VMs outlive the runner."""

    def vm_health(self) -> VmHealth:
        return self._host.health()

    async def probe(self) -> str | None:
        return None if kvm_available() else "KVM is not available on this host"

    async def _create_vm(
        self,
        name: str,
        job_id: str,
        workdir: str,
        max_duration: float | None,
        shadow_root: Path,
    ) -> Vm:
        """Boot the run's VM idle, holding its slot until `detach` or `destroy`.

        The shadow root stays this transport's, `release` removes it. A cancel
        waits for the boot to end, since the SDK finishes it either way, and
        destroys the VM.
        """
        host = self._host
        boot = asyncio.ensure_future(
            host.create(
                name,
                "run",
                workdir=workdir,
                mounts=run_volumes(
                    workdir,
                    job_id,
                    pixi=host.pixi,
                    settings=host.settings,
                    site_tier=self._config.site_tier,
                    shadow_root=shadow_root,
                ),
                ephemeral=False,
                detached=True,
                labels={
                    LABEL_KIND: KIND_RUN,
                    LABEL_JOB: job_id,
                    LABEL_WORKDIR: workdir,
                },
                max_duration=max_duration,
                shadow_root=None,
                busy=RunnerBusyError,
                wait=0,
            )
        )
        try:
            return await asyncio.shield(boot)
        except asyncio.CancelledError:
            await asyncio.shield(self._discard_boot(boot, job_id))
            raise

    async def _discard_boot(self, boot: asyncio.Future[Vm], job_id: str) -> None:
        """Wait for a cancelled boot to end and destroy what it booted."""
        await asyncio.wait([boot])
        if boot.exception() is None:
            await self._destroy_quietly(boot.result(), job_id, "a cancel during boot")

    async def _launch_wrapper(self, vm: Vm, script: str, workdir: str) -> None:
        """Start the run's wrapper as a daemon inside the booted guest.

        `setsid` plus closed stdio lets `shell` return at once while the wrapper keeps
        running.
        """
        start = f"setsid bash {shlex.quote(script)} </dev/null >/dev/null 2>&1 &"
        await vm.shell(start, cwd=workdir, timeout=STOP_TIMEOUT)

    async def _replace_stale_vm(
        self,
        name: str,
        job_id: str,
        workdir: str,
        max_duration: float | None,
        shadow_root: Path,
    ) -> Vm | None:
        """Handle `SandboxAlreadyExistsError`.

        The result is `None` for a relaunch of a live duplicate, else a fresh VM.
        `LaunchError` for a VM of another workdir, which is left as it is.
        """
        try:
            existing = await self._host.get(name)
            if existing is not None and _vm_workdir(existing) != workdir:
                self._cancelled_during_launch.discard((job_id, workdir))
                logger.warning(
                    "run VM name is taken by another workdir",
                    extra={"job_id": job_id, "vm": name},
                )
                msg = "The run VM failed to start"
                raise LaunchError(msg)
            if existing is not None and await existing.live():
                return None
            if existing is not None:
                await existing.destroy(force=True)
            return await self._create_vm(
                name, job_id, workdir, max_duration, shadow_root
            )
        except MicrosandboxError as e:
            # No post-create tombstone check runs, so consume it here.
            self._cancelled_during_launch.discard((job_id, workdir))
            raise _launch_failed(e, job_id) from e

    async def spawn_detached(
        self,
        script: str,
        *,
        job_id: str,
        workdir: str,
        max_duration: float | None = None,
    ) -> None:
        """Boot the run's VM and daemonise its wrapper, `RunnerBusyError` at the cap."""
        try:
            await self._spawn_in_slot(
                script, job_id=job_id, workdir=workdir, max_duration=max_duration
            )
        except RunnerBusyError:
            # No post-create tombstone check runs, so consume it here.
            self._cancelled_during_launch.discard((job_id, workdir))
            raise

    async def _destroy_quietly(self, vm: Vm, job_id: str, why: str) -> None:
        """Destroy `vm`, logging a `MicrosandboxError` instead of raising it."""
        try:
            await vm.destroy(force=True)
        except MicrosandboxError:
            logger.warning(
                "failed to destroy run VM after %s",
                why,
                exc_info=True,
                extra={"job_id": job_id},
            )

    async def _spawn_in_slot(
        self,
        script: str,
        *,
        job_id: str,
        workdir: str,
        max_duration: float | None,
    ) -> None:
        name = vm_name(job_id)

        # A stale tombstone from an earlier attempt would self-destruct this spawn.
        self._cancelled_during_launch.discard((job_id, workdir))

        shadow_root = _shadow_root(job_id, workdir)
        await asyncio.to_thread(_make_run_bind_dirs, shadow_root, self._config)

        vm: Vm | None
        try:
            vm = await self._create_vm(name, job_id, workdir, max_duration, shadow_root)
        except SandboxAlreadyExistsError:
            vm = await self._replace_stale_vm(
                name, job_id, workdir, max_duration, shadow_root
            )
            if vm is None:
                return
        except MicrosandboxError as e:
            # No post-create tombstone check runs, so consume it here.
            self._cancelled_during_launch.discard((job_id, workdir))
            raise _launch_failed(e, job_id) from e

        if (job_id, workdir) in self._cancelled_during_launch:
            # `terminate` ran mid-boot and left a tombstone, so the cancel wins.
            self._cancelled_during_launch.discard((job_id, workdir))
            await self._destroy_quietly(vm, job_id, "a cancel during launch")
            msg = "The run was cancelled while its VM was starting"
            raise LaunchError(msg)

        # A failure here leaves an idle VM holding a `max_vms` slot, so tear it down.
        try:
            await self._launch_wrapper(vm, script, workdir)
        except MicrosandboxError as e:
            await self._destroy_quietly(vm, job_id, "a failed wrapper launch")
            raise _launch_failed(e, job_id, "run wrapper failed to launch") from e
        except BaseException:
            # A cancel mid-launch must not leak the slot.
            await asyncio.shield(self._destroy_quietly(vm, job_id, "an abort"))
            raise

        try:
            await vm.detach()
        except BaseException:
            await asyncio.shield(self._destroy_quietly(vm, job_id, "a failed detach"))
            raise

    async def _own_vm(self, job_id: str, workdir: str) -> Vm | None:
        """Return the run's VM, only when it belongs to `workdir`.

        A job id alone is not proof, as a guest can write a run directory naming
        another project's job.
        """
        vm = await self._host.get(vm_name(job_id))
        if vm is not None and _vm_workdir(vm) != workdir:
            logger.warning(
                "run VM belongs to another workdir",
                extra={"job_id": job_id, "vm": vm.name},
            )
            return None
        return vm

    async def holds(self, job_id: str, workdir: str) -> bool:
        try:
            return await self._own_vm(job_id, workdir) is not None
        except MicrosandboxError as e:
            msg = "The run VM could not be looked up"
            raise TransportError(msg) from e

    async def is_alive(self, job_id: str, workdir: str) -> bool:
        vm = await self._own_vm(job_id, workdir)
        if vm is not None and await vm.live():
            return True
        return await self._launching(job_id, workdir)

    async def terminate(
        self,
        job_id: str,
        workdir: str,
        *,
        force: bool = False,
    ) -> bool:
        vm = await self._own_vm(job_id, workdir)
        if vm is not None:
            try:
                if force:
                    await vm.kill(STOP_TIMEOUT)
                else:
                    try:
                        await vm.stop(STOP_TIMEOUT)
                    except StopTimeoutError:
                        await vm.kill(STOP_TIMEOUT)
            except SandboxNotFoundError:
                # A VM still booting is listed before `stop` can reach it.
                pass
            else:
                return True
        self._cancelled_during_launch.add((job_id, workdir))
        return False

    async def confirm_stopped(self, job_id: str, workdir: str) -> None:
        """Destroy the run's VM, if any, `TransportError` unless it is gone."""
        try:
            vm = await self._own_vm(job_id, workdir)
            if vm is None:
                return
            with contextlib.suppress(SandboxNotFoundError):
                await vm.destroy(force=True)
            left = await self._own_vm(job_id, workdir)
            alive = left is not None and await left.live()
        except MicrosandboxError as e:
            logger.warning(
                "failed to destroy run VM", exc_info=True, extra={"job_id": job_id}
            )
            msg = "The run VM could not be destroyed"
            raise TransportError(msg) from e
        if alive:
            msg = "The run VM is still running after its destroy"
            raise TransportError(msg)

    async def release(self, job_id: str, workdir: str) -> None:
        """Destroy the run's VM, if any, and drop its shadow scratch.

        Idempotent. It also clears any `_cancelled_during_launch` tombstone, which
        bounds that set.
        """
        self._cancelled_during_launch.discard((job_id, workdir))
        await self.confirm_stopped(job_id, workdir)
        await asyncio.to_thread(
            shutil.rmtree, str(_shadow_root(job_id, workdir)), ignore_errors=True
        )
