"""Unit tests for `MicroVMTransport` over a started `VmHost` on the fake SDK."""

from __future__ import annotations

import asyncio
import logging
import os
import shlex
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

import pytest
from microsandbox import (
    MicrosandboxError,
    SandboxNotFoundError,
    SandboxStatus,
    StopTimeoutError,
)

from runner import _control as control
from runner._backend import ShellBackend
from runner._config import RunnerConfig
from runner._errors import (
    JobNotFoundError,
    LaunchError,
    RunnerBusyError,
    TransportError,
)
from runner._transports import LocalFiles, ProcessTransport
from runner._vm import MicroVMTransport, VmCap, VmHost
from runner._vm import host as host_module
from runner._vm import transport as transport_module
from runner._vm.host import LABEL_JOB, LABEL_KIND, LABEL_WORKDIR
from runner._vm.transport import vm_name
from tests.support.fakes.sdk import (
    FakeExecHandle,
    FakeImage,
    FakeSandbox,
    FakeSandboxSDK,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from runner._vm import VmSettings

WORKDIR = "/work/project"
JOB_ID = "job-1"


@pytest.fixture(autouse=True)
def _real_workdir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The workdir must exist on disk."""
    monkeypatch.setattr(sys.modules[__name__], "WORKDIR", str(tmp_path / "project"))


class MakeTransport(Protocol):
    async def __call__(self, *, max_vms: int = 1, **config: Any) -> MicroVMTransport:
        """A transport over a started host whose cap is sized `max_vms` and answers busy at once, `config` overriding `RunnerConfig` fields."""
        ...


def _seed(
    sdk: FakeSandboxSDK,
    *,
    name: str,
    status: SandboxStatus = SandboxStatus.RUNNING,
    labels: dict[str, str] | None = None,
    workdir: str | None = None,
) -> FakeSandbox:
    """A VM the SDK already holds, as a previous exec host left it, in `WORKDIR` unless given."""
    sandbox = FakeSandbox(
        sdk, name=name, status=status, labels=labels, workdir=workdir or WORKDIR
    )
    sdk.handles[name] = sandbox
    return sandbox


async def _start_host(
    vm_settings: Callable[..., VmSettings], fake_sdk: FakeSandboxSDK, max_vms: int
) -> VmHost:
    host = VmHost(vm_settings(), VmCap(max_vms, 0.0))
    await host.start()
    # The boot probe's own create is `test_host.py`'s, not the transport's.
    fake_sdk.create_calls.clear()
    return host


@pytest.fixture
async def started_host(
    fake_sdk: FakeSandboxSDK, vm_settings: Callable[..., VmSettings]
) -> VmHost:
    return await _start_host(vm_settings, fake_sdk, 1)


@pytest.fixture
def make_transport(
    fake_sdk: FakeSandboxSDK, vm_settings: Callable[..., VmSettings]
) -> MakeTransport:
    async def _make(*, max_vms: int = 1, **config: Any) -> MicroVMTransport:
        host = await _start_host(vm_settings, fake_sdk, max_vms)
        config.setdefault("local_runtime", "microvm")
        config.setdefault("pixi", host.pixi)
        return MicroVMTransport(RunnerConfig(**config), host)

    return _make


class TestSpawnDetached:
    async def test_boots_idle_then_daemonises_the_wrapper(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK, tmp_path: Path
    ) -> None:
        transport = await make_transport()
        script = str(tmp_path / "run.sh")

        await transport.spawn_detached(
            script, job_id=JOB_ID, workdir=WORKDIR, max_duration=3600
        )

        [call] = fake_sdk.create_calls
        assert call["name"] == f"run-{JOB_ID}"
        # The VM boots idle, the wrapper is not its main command.
        assert "cmd" not in call
        assert call["labels"] == {
            LABEL_KIND: "run",
            LABEL_JOB: JOB_ID,
            LABEL_WORKDIR: WORKDIR,
        }
        assert call["max_duration"] == 3600
        assert call["detached"] is True
        assert call["ephemeral"] is False

        # The wrapper is daemonised by a follow-up shell call, then detached.
        handle = fake_sdk.handles[f"run-{JOB_ID}"]
        [shell_call] = handle.shell_calls
        assert shell_call["command"] == (
            f"setsid bash {shlex.quote(script)} </dev/null >/dev/null 2>&1 &"
        )
        assert shell_call["cwd"] == WORKDIR
        assert handle.detached is True

    async def test_wrapper_launch_failure_tears_down_the_sandbox(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """A booted VM whose wrapper launch fails is destroyed before the `LaunchError` propagates, so it holds no slot."""

        fake_sdk.shell_error = MicrosandboxError("shell failed")
        transport = await make_transport()
        name = vm_name(JOB_ID)

        with (
            caplog.at_level(logging.WARNING),
            pytest.raises(LaunchError, match="The run VM failed to start"),
        ):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )

        # The sandbox was created, then destroyed on the failed launch.
        assert len(fake_sdk.create_calls) == 1
        assert name not in fake_sdk.handles
        assert any(
            r.levelno == logging.WARNING and r.job_id == JOB_ID for r in caplog.records
        )
        assert transport._host.cap._reserved == {}

    async def test_running_duplicate_is_treated_as_success(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK, tmp_path: Path
    ) -> None:
        """At `max_vms=1`, an idempotent relaunch of a live job does not count its own sandbox against the cap."""
        transport = await make_transport(max_vms=1)
        name = vm_name(JOB_ID)
        _seed(
            fake_sdk,
            name=name,
            status=SandboxStatus.RUNNING,
            labels={LABEL_KIND: "run"},
        )

        await transport.spawn_detached(
            str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
        )

        # No second create for a duplicate that is already live.
        assert len(fake_sdk.create_calls) == 1

    async def test_stopped_duplicate_is_destroyed_and_recreated(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK, tmp_path: Path
    ) -> None:
        transport = await make_transport(max_vms=1)
        name = vm_name(JOB_ID)
        stale = _seed(
            fake_sdk,
            name=name,
            status=SandboxStatus.STOPPED,
            labels={LABEL_KIND: "run"},
        )

        await transport.spawn_detached(
            str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
        )

        assert stale.destroy_calls == 1
        assert len(fake_sdk.create_calls) == 2
        assert fake_sdk.handles[name].vm_status == SandboxStatus.RUNNING

    @pytest.mark.parametrize(
        "case", ["create", "recreate", "stale-destroy", "stale-lookup"]
    )
    async def test_a_microsandbox_error_becomes_launch_error_with_warning(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
        case: str,
    ) -> None:
        """A dead VM that cannot be destroyed or looked up still holds the name, so the launch fails."""
        cause: BaseException | None = None
        if case != "create":
            seeded = _seed(fake_sdk, name=vm_name(JOB_ID), status=SandboxStatus.STOPPED)
        transport = await make_transport()
        if case in {"create", "recreate"}:
            fake_sdk.create_error = MicrosandboxError
        elif case == "stale-destroy":
            cause = seeded.destroy_error = MicrosandboxError("destroy failed")
        else:
            cause = fake_sdk.get_error = MicrosandboxError("lookup failed")

        with (
            caplog.at_level(logging.WARNING),
            pytest.raises(LaunchError, match="The run VM failed to start") as excinfo,
        ):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )

        if cause is not None:
            assert excinfo.value.__cause__ is cause
        [record] = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert record.job_id == JOB_ID
        assert record.exc_info is not None
        if case == "stale-destroy":
            assert len(fake_sdk.create_calls) == 1
        if case == "stale-lookup":
            assert seeded.destroy_calls == 0

    @pytest.mark.parametrize("failing_step", ["destroy", "recreate"])
    async def test_failed_replacement_clears_a_concurrent_tombstone(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        failing_step: str,
    ) -> None:
        """No post-create tombstone check runs after a failed replacement, so it consumes the tombstone."""
        seeded = _seed(fake_sdk, name=vm_name(JOB_ID), status=SandboxStatus.STOPPED)
        transport = await make_transport()
        if failing_step == "destroy":
            seeded.destroy_error = MicrosandboxError("destroy failed")
        else:
            fake_sdk.create_error = MicrosandboxError
        real_get = fake_sdk.get

        async def _get_with_concurrent_cancel(name: str) -> Any:
            # The cancel sees no VM yet, so it leaves a tombstone.
            monkeypatch.setattr(fake_sdk, "get", real_get)
            fake_sdk.get_error = SandboxNotFoundError(name)
            assert await transport.terminate(JOB_ID, WORKDIR) is False
            fake_sdk.get_error = None
            return await real_get(name)

        monkeypatch.setattr(fake_sdk, "get", _get_with_concurrent_cancel)

        with pytest.raises(LaunchError, match="The run VM failed to start"):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )

        assert (JOB_ID, WORKDIR) not in transport._cancelled_during_launch


class TestIsAlive:
    async def test_true_for_starting_or_running(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK
    ) -> None:
        transport = await make_transport()
        name = vm_name(JOB_ID)
        for status in (SandboxStatus.STARTING, SandboxStatus.RUNNING):
            _seed(fake_sdk, name=name, status=status)
            assert await transport.is_alive(JOB_ID, WORKDIR) is True

    async def test_false_for_other_statuses(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK
    ) -> None:
        transport = await make_transport()
        name = vm_name(JOB_ID)
        for status in (SandboxStatus.STOPPED, SandboxStatus.CRASHED):
            _seed(fake_sdk, name=name, status=status)
            assert await transport.is_alive(JOB_ID, WORKDIR) is False

    async def test_false_when_sandbox_not_found(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK
    ) -> None:
        transport = await make_transport()
        assert await transport.is_alive(JOB_ID, WORKDIR) is False

    @pytest.mark.parametrize(
        ("age", "config", "alive"),
        [
            pytest.param(0, {}, True, id="inside-the-launch-window"),
            pytest.param(3600, {}, False, id="outside-the-launch-window"),
            pytest.param(
                500, {"launch_timeout": 1000.0}, True, id="timeout-from-the-config"
            ),
        ],
    )
    async def test_a_handleless_job_is_alive_inside_the_launch_window(
        self,
        make_transport: MakeTransport,
        tmp_path: Path,
        age: float,
        config: dict[str, float],
        *,
        alive: bool,
    ) -> None:
        transport = await make_transport(**config)
        workdir = str(tmp_path)
        script = Path(control.control_file(workdir, JOB_ID, control.RUN_SCRIPT))
        script.parent.mkdir(parents=True)
        script.write_text("#!/bin/bash\n")
        past = time.time() - age
        os.utime(script, (past, past))

        assert await transport.is_alive(JOB_ID, workdir) is alive


class TestProbe:
    async def test_none_when_kvm_is_available(
        self, make_transport: MakeTransport, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(transport_module, "kvm_available", lambda: True)

        assert await (await make_transport()).probe() is None

    async def test_names_the_missing_kvm_otherwise(
        self, make_transport: MakeTransport, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(transport_module, "kvm_available", lambda: False)

        assert (
            await (await make_transport()).probe()
            == "KVM is not available on this host"
        )


class TestTerminate:
    @pytest.mark.parametrize(
        ("force", "stop_times_out", "stops", "kills"),
        [
            pytest.param(True, False, 0, 1, id="force-maps-to-kill"),
            pytest.param(False, False, 1, 0, id="default-maps-to-stop"),
            pytest.param(False, True, 1, 1, id="stop-timeout-escalates-to-kill"),
        ],
    )
    async def test_terminate_stops_or_kills_the_vm(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        *,
        force: bool,
        stop_times_out: bool,
        stops: int,
        kills: int,
    ) -> None:
        transport = await make_transport()
        name = vm_name(JOB_ID)
        handle = _seed(fake_sdk, name=name, status=SandboxStatus.RUNNING)
        if stop_times_out:
            handle.stop_error = StopTimeoutError(name)

        assert await transport.terminate(JOB_ID, WORKDIR, force=force) is True
        assert handle.stop_calls == stops
        assert handle.kill_calls == kills

    async def test_a_missing_sandbox_is_false_and_records_the_job_id(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK
    ) -> None:
        transport = await make_transport()

        assert await transport.terminate(JOB_ID, WORKDIR) is False
        assert (JOB_ID, WORKDIR) in transport._cancelled_during_launch

    async def test_booting_sandbox_stop_cannot_reach_records_the_job_id(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK
    ) -> None:
        """A VM still booting is listed before `stop` can reach it, and that cancel leaves the tombstone instead of raising."""
        transport = await make_transport()
        name = vm_name(JOB_ID)
        handle = _seed(fake_sdk, name=name, status=SandboxStatus.STARTING)

        handle.stop_error = SandboxNotFoundError(name)

        assert await transport.terminate(JOB_ID, WORKDIR) is False
        assert (JOB_ID, WORKDIR) in transport._cancelled_during_launch

    async def test_live_sandbox_is_not_recorded(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK
    ) -> None:
        transport = await make_transport()
        name = vm_name(JOB_ID)
        _seed(fake_sdk, name=name, status=SandboxStatus.RUNNING)

        await transport.terminate(JOB_ID, WORKDIR)

        assert (JOB_ID, WORKDIR) not in transport._cancelled_during_launch


class TestCancelDuringLaunch:
    """A cancel landing while the run VM is being created still wins, `spawn_detached` destroying the sandbox it just booted."""

    async def test_terminate_landing_during_boot_destroys_the_fresh_sandbox_and_raises(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """`terminate` running concurrently with `spawn_detached` finds no sandbox yet and records the tombstone.

        The fake's `create` has no await gap, so the race is reproduced by calling `terminate` from inside `create`.
        """
        transport = await make_transport()
        name = vm_name(JOB_ID)
        real_create = fake_sdk.create
        created_handles: list[FakeSandbox] = []

        async def _create_with_concurrent_cancel(
            create_name: str, **kwargs: Any
        ) -> FakeSandbox:
            assert await transport.terminate(JOB_ID, WORKDIR) is False
            handle = await real_create(create_name, **kwargs)
            created_handles.append(handle)
            return handle

        monkeypatch.setattr(fake_sdk, "create", _create_with_concurrent_cancel)

        with pytest.raises(LaunchError, match="cancelled while its VM was starting"):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )

        # Destroyed and never handed off to the wrapper launch.
        [handle] = created_handles
        assert handle.shell_calls == []
        assert handle.detached is False
        assert name not in fake_sdk.handles
        assert (JOB_ID, WORKDIR) not in transport._cancelled_during_launch

    async def test_terminate_between_boot_and_wrapper_launch_does_not_start_the_run_again(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The cancel finds the booted VM, so it stops it and leaves no tombstone."""
        transport = await make_transport()
        real_create = fake_sdk.create
        booted: list[FakeSandbox] = []

        async def _create_then_cancel(create_name: str, **kwargs: Any) -> FakeSandbox:
            sandbox = await real_create(create_name, **kwargs)
            booted.append(sandbox)
            assert await transport.terminate(JOB_ID, WORKDIR) is True
            return sandbox

        monkeypatch.setattr(fake_sdk, "create", _create_then_cancel)

        with pytest.raises(LaunchError):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )

        [sandbox] = booted
        assert sandbox.shell_calls == []
        assert sandbox.vm_status == SandboxStatus.STOPPED
        assert vm_name(JOB_ID) not in fake_sdk.handles
        assert transport._host.cap._reserved == {}

    async def test_a_tombstone_of_an_earlier_attempt_does_not_cancel_a_later_spawn(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK, tmp_path: Path
    ) -> None:
        transport = await make_transport()
        assert await transport.terminate(JOB_ID, WORKDIR) is False
        assert (JOB_ID, WORKDIR) in transport._cancelled_during_launch

        await transport.spawn_detached(
            str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
        )

        assert fake_sdk.handles[vm_name(JOB_ID)].detached is True

    async def test_runner_busy_at_the_cap_still_clears_a_concurrent_tombstone(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """`RunnerBusyError` skips the post-create tombstone check, so it must discard the tombstone itself or the set entry leaks."""
        transport = await make_transport(max_vms=1)
        _seed(
            fake_sdk,
            name="run-other",
            status=SandboxStatus.RUNNING,
            labels={LABEL_KIND: "run"},
        )
        real_names = host_module.live_vm_names

        async def _names_with_concurrent_cancel() -> set[str]:
            assert await transport.terminate(JOB_ID, WORKDIR) is False
            return await real_names()

        monkeypatch.setattr(host_module, "live_vm_names", _names_with_concurrent_cancel)

        with pytest.raises(RunnerBusyError):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )

        assert (JOB_ID, WORKDIR) not in transport._cancelled_during_launch

    async def test_full_cap_raises_runner_busy_and_never_creates_a_vm(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
    ) -> None:
        """A call VM holds a slot of the same cap, so a run spawn answers busy."""
        _seed(
            fake_sdk,
            name="call-other",
            status=SandboxStatus.RUNNING,
            labels={LABEL_KIND: "call"},
        )
        transport = await make_transport(max_vms=1)

        with pytest.raises(RunnerBusyError):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )

        assert fake_sdk.create_calls == []

    async def test_generic_create_error_still_clears_a_concurrent_tombstone(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The `_create_vm` `MicrosandboxError` handler skips the tombstone check too, so it must discard the tombstone itself."""
        transport = await make_transport()
        real_create = fake_sdk.create

        async def _create_with_concurrent_cancel(
            name: str, **kwargs: Any
        ) -> FakeSandbox:
            assert await transport.terminate(JOB_ID, WORKDIR) is False
            return await real_create(name, **kwargs)

        fake_sdk.create_error = MicrosandboxError
        monkeypatch.setattr(fake_sdk, "create", _create_with_concurrent_cancel)

        with pytest.raises(LaunchError, match="The run VM failed to start"):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )

        assert (JOB_ID, WORKDIR) not in transport._cancelled_during_launch


class TestRelease:
    async def test_clears_a_recorded_tombstone(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK
    ) -> None:
        """`release` bounds `_cancelled_during_launch`, so a tombstone no `spawn_detached` consumed does not live forever."""
        transport = await make_transport()
        await transport.terminate(JOB_ID, WORKDIR)
        assert (JOB_ID, WORKDIR) in transport._cancelled_during_launch

        await transport.release(JOB_ID, WORKDIR)

        assert (JOB_ID, WORKDIR) not in transport._cancelled_during_launch

    async def test_destroys_and_removes_shadow_dir(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK
    ) -> None:
        transport = await make_transport()
        name = vm_name(JOB_ID)
        handle = _seed(fake_sdk, name=name, status=SandboxStatus.STOPPED)
        shadow_root = transport_module._shadow_root(JOB_ID, WORKDIR)
        shadow_root.mkdir(parents=True, exist_ok=True)
        (shadow_root / "marker").write_text("x")

        await transport.release(JOB_ID, WORKDIR)

        assert handle.destroy_calls == 1
        assert not shadow_root.exists()

    @pytest.mark.parametrize("call", ["release", "confirm_stopped"])
    @pytest.mark.parametrize("failure", ["destroy-raises", "still-live"])
    async def test_a_vm_not_confirmed_gone_raises(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        monkeypatch: pytest.MonkeyPatch,
        call: str,
        failure: str,
    ) -> None:
        transport = await make_transport()
        seeded = _seed(fake_sdk, name=vm_name(JOB_ID))
        if failure == "destroy-raises":
            seeded.destroy_error = MicrosandboxError("destroy failed")
        else:

            async def _no_op_destroy(**_kwargs: Any) -> None:
                pass

            monkeypatch.setattr(seeded, "destroy", _no_op_destroy)
        shadow_root = transport_module._shadow_root(JOB_ID, WORKDIR)
        shadow_root.mkdir(parents=True, exist_ok=True)

        with pytest.raises(TransportError):
            await getattr(transport, call)(JOB_ID, WORKDIR)

        # The VM may still use its scratch.
        assert shadow_root.exists()


class TestForeignWorkdir:
    """A job id alone never reaches a VM: its workdir must match the caller's."""

    @pytest.mark.parametrize("source", ["label", "vm-workdir"])
    @pytest.mark.parametrize("call", ["release", "terminate", "confirm_stopped"])
    async def test_another_projects_live_vm_survives(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
        call: str,
        source: str,
    ) -> None:
        transport = await make_transport()
        victim = str(tmp_path / "victim")
        handle = _seed(
            fake_sdk,
            name=vm_name(JOB_ID),
            labels={LABEL_WORKDIR: victim} if source == "label" else {},
            workdir=None if source == "label" else victim,
        )

        with caplog.at_level(logging.WARNING):
            await getattr(transport, call)(JOB_ID, WORKDIR)

        assert fake_sdk.handles[vm_name(JOB_ID)] is handle
        assert (handle.stop_calls, handle.kill_calls, handle.destroy_calls) == (0, 0, 0)
        assert any(
            r.levelno == logging.WARNING and r.job_id == JOB_ID for r in caplog.records
        )

    async def test_is_neither_held_nor_alive(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
    ) -> None:
        transport = await make_transport()
        _seed(fake_sdk, name=vm_name(JOB_ID), workdir=str(tmp_path / "victim"))

        assert await transport.holds(JOB_ID, WORKDIR) is False
        assert await transport.is_alive(JOB_ID, WORKDIR) is False


class TestForeignNameAndBoot:
    @pytest.mark.parametrize("status", [SandboxStatus.RUNNING, SandboxStatus.STOPPED])
    async def test_a_name_clash_with_a_foreign_workdir_raises(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
        status: SandboxStatus,
    ) -> None:
        transport = await make_transport()
        foreign = _seed(
            fake_sdk,
            name=vm_name(JOB_ID),
            status=status,
            workdir=str(tmp_path / "victim"),
        )

        with pytest.raises(LaunchError):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )

        assert fake_sdk.handles[vm_name(JOB_ID)] is foreign
        assert foreign.destroy_calls == 0
        assert foreign.shell_calls == []

    @pytest.mark.parametrize("boot", ["fresh", "replacement"])
    async def test_a_cancel_mid_boot_leaves_no_vm_and_no_slot(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        boot: str,
    ) -> None:
        """The SDK finishes a boot whose caller was cancelled, so the transport has to wait for it."""
        if boot == "replacement":
            _seed(fake_sdk, name=vm_name(JOB_ID), status=SandboxStatus.STOPPED)
        transport = await make_transport()
        real_create = fake_sdk.create
        booting = asyncio.Event()
        finish = asyncio.Event()
        booted: list[FakeSandbox] = []

        async def _slow_create(name: str, **kwargs: Any) -> FakeSandbox:
            if name in fake_sdk.handles:
                return await real_create(name, **kwargs)
            booting.set()
            await finish.wait()
            booted.append(await real_create(name, **kwargs))
            return booted[-1]

        monkeypatch.setattr(fake_sdk, "create", _slow_create)
        spawn = asyncio.create_task(
            transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )
        )
        await booting.wait()
        spawn.cancel()
        # Let the cancel land while the boot is still pending.
        await asyncio.sleep(0)
        finish.set()

        with pytest.raises(asyncio.CancelledError):
            await spawn

        [sandbox] = booted
        assert sandbox.destroy_calls == 1
        assert vm_name(JOB_ID) not in fake_sdk.handles
        assert transport._host.cap._reserved == {}

    async def test_a_forged_sibling_neither_clears_the_tombstone_nor_the_scratch(
        self,
        make_transport: MakeTransport,
        tmp_path: Path,
    ) -> None:
        transport = await make_transport()
        forger = str(tmp_path / "forger")
        await transport.terminate(JOB_ID, WORKDIR)
        scratch = transport_module._shadow_root(JOB_ID, WORKDIR)
        scratch.mkdir(parents=True, exist_ok=True)

        await transport.release(JOB_ID, forger)

        assert (JOB_ID, WORKDIR) in transport._cancelled_during_launch
        assert scratch.exists()


class TestHolds:
    async def test_a_stopped_vm_is_held_until_its_stop_is_confirmed(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK
    ) -> None:
        transport = await make_transport()
        _seed(fake_sdk, name=vm_name(JOB_ID), status=SandboxStatus.STOPPED)
        assert await transport.holds(JOB_ID, WORKDIR) is True

        await transport.confirm_stopped(JOB_ID, WORKDIR)

        assert await transport.holds(JOB_ID, WORKDIR) is False

    async def test_a_failed_lookup_raises_rather_than_reading_as_not_held(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK
    ) -> None:
        transport = await make_transport()
        fake_sdk.get_error = MicrosandboxError("lookup failed")

        with pytest.raises(TransportError):
            await transport.holds(JOB_ID, WORKDIR)


class TestNoGuestWritableSpan:
    async def test_spawn_leaves_no_vm_json_in_the_control_dir(
        self, make_transport: MakeTransport, tmp_path: Path
    ) -> None:
        transport = await make_transport()
        workdir = str(tmp_path)

        await transport.spawn_detached(
            str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=workdir
        )

        assert not Path(control.control_file(workdir, JOB_ID, "vm.json")).exists()
        assert await transport.usage(JOB_ID, workdir) == []


class TestStartSweep:
    async def test_stops_and_destroys_an_orphan_with_no_run_script(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK, tmp_path: Path
    ) -> None:
        workdir = tmp_path / "work"
        workdir.mkdir()
        name = "run-orphan"
        handle = _seed(
            fake_sdk,
            name=name,
            status=SandboxStatus.RUNNING,
            labels={
                LABEL_KIND: "run",
                LABEL_JOB: "orphan",
                LABEL_WORKDIR: str(workdir),
            },
        )
        transport = await make_transport()

        await transport.start()

        assert handle.stop_calls == 1
        assert handle.destroy_calls == 1
        assert name not in fake_sdk.handles

    async def test_destroys_an_orphan_whose_stop_times_out(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK, tmp_path: Path
    ) -> None:
        workdir = tmp_path / "work"
        workdir.mkdir()
        name = "run-orphan"
        handle = _seed(
            fake_sdk,
            name=name,
            status=SandboxStatus.RUNNING,
            labels={
                LABEL_KIND: "run",
                LABEL_JOB: "orphan",
                LABEL_WORKDIR: str(workdir),
            },
        )

        handle.stop_error = StopTimeoutError(name)
        transport = await make_transport()

        await transport.start()

        assert handle.destroy_calls == 1
        assert name not in fake_sdk.handles

    async def test_keeps_a_sandbox_with_a_live_control_dir(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK, tmp_path: Path
    ) -> None:
        workdir = tmp_path / "work"
        job_id = "live"
        ctl = Path(str(control.control_dir(str(workdir), job_id)))
        ctl.mkdir(parents=True)
        (ctl / control.RUN_SCRIPT).write_text("#!/bin/bash\n")
        name = f"run-{job_id}"
        handle = _seed(
            fake_sdk,
            name=name,
            status=SandboxStatus.RUNNING,
            labels={
                LABEL_KIND: "run",
                LABEL_JOB: job_id,
                LABEL_WORKDIR: str(workdir),
            },
        )
        transport = await make_transport()

        await transport.start()

        assert handle.stop_calls == 0
        assert handle.destroy_calls == 0
        assert name in fake_sdk.handles

    async def test_falls_back_to_name_suffix_and_workdir_key_when_labels_absent(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK, tmp_path: Path
    ) -> None:
        """Only `LABEL_KIND` is set, so the job id and workdir come from the name's `run-` suffix and `config()["workdir"]`."""
        workdir = tmp_path / "work"
        job_id = "nolabels"
        ctl = Path(str(control.control_dir(str(workdir), job_id)))
        ctl.mkdir(parents=True)
        (ctl / control.RUN_SCRIPT).write_text("#!/bin/bash\n")
        name = f"run-{job_id}"
        handle = _seed(
            fake_sdk,
            name=name,
            status=SandboxStatus.RUNNING,
            labels={LABEL_KIND: "run"},
            workdir=str(workdir),
        )
        transport = await make_transport()

        await transport.start()

        assert handle.stop_calls == 0
        assert handle.destroy_calls == 0
        assert name in fake_sdk.handles


def test_is_a_local_files_sibling_defining_none_of_its_names() -> None:
    assert issubclass(MicroVMTransport, LocalFiles)
    assert not issubclass(MicroVMTransport, ProcessTransport)
    own = set(vars(MicroVMTransport)) & set(vars(LocalFiles))
    assert {n for n in own if not n.startswith(("__", "_abc"))} == set()


class TestPagination:
    async def test_sweep_walks_every_page(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
    ) -> None:
        fake_sdk.page_size = 1
        for i in range(3):
            name = f"run-old-{i}"
            _seed(
                fake_sdk,
                name=name,
                status=SandboxStatus.STOPPED,
                labels={LABEL_KIND: "run"},
            )
        transport = await make_transport()

        await transport.start()

        # All three handles were destroyed, so the sweep read past the first page.
        assert fake_sdk.handles == {}
        assert len(fake_sdk.list_with_cursors) >= 3

    async def test_count_live_sandboxes_walks_every_page(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
    ) -> None:
        """`max_vms=3` over three live sandboxes, one per page, so the cap only fires if `live_vm_names` totals every page."""
        fake_sdk.page_size = 1
        for i in range(3):
            name = f"run-other-{i}"
            _seed(
                fake_sdk,
                name=name,
                status=SandboxStatus.RUNNING,
                labels={LABEL_KIND: "run"},
            )
        transport = await make_transport(max_vms=3)

        with pytest.raises(RunnerBusyError):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )


class TestHostSeam:
    async def test_start_makes_no_sandbox_create_and_no_image_call(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        fake_image: FakeImage,
    ) -> None:
        transport = await make_transport()
        fake_image.get_calls.clear()
        fake_image.oci_calls.clear()
        fake_image.load_calls.clear()

        await transport.start()

        assert fake_sdk.create_calls == []
        assert (fake_image.get_calls, fake_image.oci_calls, fake_image.load_calls) == (
            [],
            [],
            [],
        )

    async def test_spawn_detached_reserves_a_slot_until_the_detach(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        transport = await make_transport(max_vms=2)
        name = vm_name(JOB_ID)
        reserved_at_shell: list[dict[str, int]] = []
        real_shell = FakeSandbox.shell_stream

        async def _spy_shell(
            self: FakeSandbox, *args: Any, **kwargs: Any
        ) -> FakeExecHandle:
            reserved_at_shell.append(dict(transport._host.cap._reserved))
            return await real_shell(self, *args, **kwargs)

        monkeypatch.setattr(FakeSandbox, "shell_stream", _spy_shell)
        await transport.spawn_detached(
            str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
        )

        assert reserved_at_shell == [{name: 1}]
        assert fake_sdk.handles[name].detached is True
        assert transport._host.cap._reserved == {}

    async def test_a_cancel_during_the_wrapper_launch_releases_the_slot(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
    ) -> None:
        transport = await make_transport()
        fake_sdk.shell_error = asyncio.CancelledError()

        with pytest.raises(asyncio.CancelledError):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )

        assert transport._host.cap._reserved == {}
        assert vm_name(JOB_ID) not in fake_sdk.handles

    @pytest.mark.parametrize(
        "error", [MicrosandboxError("detach failed"), asyncio.CancelledError()]
    )
    async def test_a_failed_detach_destroys_the_vm_and_releases_the_slot(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
        error: BaseException,
    ) -> None:
        transport = await make_transport()
        fake_sdk.detach_error = error

        with pytest.raises(type(error)):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )

        assert transport._host.cap._reserved == {}
        assert vm_name(JOB_ID) not in fake_sdk.handles

    async def test_a_full_cap_raises_busy_without_creating(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
    ) -> None:
        transport = await make_transport(max_vms=1)
        await transport._host.cap.reserve("held", wait=0, busy=RunnerBusyError)

        with pytest.raises(RunnerBusyError):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )

        assert fake_sdk.create_calls == []
        assert transport._host.cap._reserved == {"held": 1}

    async def test_vm_health_is_the_hosts(
        self, make_transport: MakeTransport, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            "runner._vm.host._read_meminfo", lambda: "MemTotal: 65536000 kB\n"
        )
        transport = await make_transport(max_vms=3)

        assert transport.vm_health() == transport._host.health()
        assert transport.vm_health().max_vms == 3
        assert transport.vm_health().image_digest == "sha256:deadbeef"

    async def test_the_shadow_root_stays_the_transports_after_a_spawn(
        self,
        started_host: VmHost,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
    ) -> None:
        del fake_sdk
        config = RunnerConfig(local_runtime="microvm", pixi=started_host.pixi)
        transport = MicroVMTransport(config, started_host)

        await transport.spawn_detached(
            str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
        )

        assert transport_module._shadow_root(JOB_ID, WORKDIR).is_dir()
        await transport.release(JOB_ID, WORKDIR)
        assert not transport_module._shadow_root(JOB_ID, WORKDIR).exists()


class TestForgedRunDirectory:
    async def test_another_projects_run_id_leaves_its_vm_live(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
    ) -> None:
        """A guest can write a run directory naming another project's run."""
        transport = await make_transport(max_vms=2)
        theirs = str(tmp_path / "theirs")
        victim = _seed(fake_sdk, name=vm_name("theirs"), workdir=theirs)
        forged = Path(control.control_file(WORKDIR, "theirs", control.RUN_SCRIPT))
        forged.parent.mkdir(parents=True)
        forged.write_text("#!/bin/bash\n")
        Path(control.control_file(WORKDIR, "theirs", control.EXIT_FILE)).write_text("0")
        backend = ShellBackend(transport, RunnerConfig(local_runtime="microvm"))

        # The sibling check releases what reads as exited, then cancel and delete.
        await backend._check_no_live_siblings("mine", WORKDIR)
        await backend.cancel("theirs", WORKDIR)
        await backend.delete("theirs", WORKDIR)
        with pytest.raises(JobNotFoundError):
            await backend.delete("theirs", WORKDIR)

        assert victim.vm_status == SandboxStatus.RUNNING
        assert fake_sdk.handles[vm_name("theirs")] is victim
