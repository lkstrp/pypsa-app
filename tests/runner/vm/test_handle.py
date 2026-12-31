"""Unit tests for `runner._vm.handle`, built through `VmHost` over the fake SDK."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

import pytest
from microsandbox import (
    ExecEventType,
    ExecTimeoutError,
    MicrosandboxError,
    SandboxReplacedError,
    SandboxStatus,
    StopTimeoutError,
)

from runner._errors import VmBusyError
from runner._vm.handle import VmExec
from runner._vm.host import KIND_CALL, KIND_RUN, LABEL_KIND, VmCap, VmHost
from runner._vm.mounts import STOP_TIMEOUT
from tests.support.fakes.sdk import FakeExecEvent, FakeExecHandle, FakeSandboxSDK

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from runner._vm import VmSettings
    from runner._vm.handle import Vm


@pytest.fixture
async def host(
    fake_sdk: FakeSandboxSDK, vm_settings: Callable[..., VmSettings]
) -> VmHost:
    vm_host = VmHost(vm_settings(), VmCap(2, 0.0))
    await vm_host.start()
    fake_sdk.create_calls.clear()
    return vm_host


async def _create(
    host: VmHost,
    name: str = "call-a",
    *,
    shadow_root: Path | None = None,
    labels: dict[str, str] | None = None,
    ephemeral: bool = True,
) -> Vm:
    return await host.create(
        name,
        "tool",
        workdir="/work",
        mounts={},
        ephemeral=ephemeral,
        detached=False,
        labels=labels if labels is not None else {LABEL_KIND: KIND_CALL},
        max_duration=60,
        shadow_root=shadow_root,
        busy=VmBusyError,
        wait=0,
    )


def _shadow(tmp_path: Path) -> Path:
    shadow = tmp_path / "shadow"
    (shadow / "app_dir").mkdir(parents=True)
    return shadow


async def test_destroy_releases_the_slot_and_removes_the_shadow_root(
    host: VmHost, fake_sdk: FakeSandboxSDK, tmp_path: Path
) -> None:
    shadow = _shadow(tmp_path)
    vm = await _create(host, shadow_root=shadow)
    handle = fake_sdk.handles["call-a"]
    assert host.cap._reserved == {"call-a": 1}

    await vm.destroy(force=True)

    assert host.cap._reserved == {}
    assert not shadow.exists()
    assert handle.destroy_kwargs == [{"force": True, "timeout": STOP_TIMEOUT}]
    assert await vm.status() == SandboxStatus.STOPPED
    assert await vm.live() is False


async def test_destroy_still_releases_and_cleans_up_when_the_sdk_raises(
    host: VmHost, fake_sdk: FakeSandboxSDK, tmp_path: Path
) -> None:
    shadow = _shadow(tmp_path)
    vm = await _create(host, shadow_root=shadow)
    fake_sdk.handles["call-a"].destroy_error = MicrosandboxError("boom")

    with pytest.raises(MicrosandboxError, match="boom"):
        await vm.destroy(force=True)

    assert host.cap._reserved == {}
    assert not shadow.exists()


async def test_destroy_logs_a_shadow_root_removal_failure_and_does_not_retry(
    host: VmHost,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    shadow = _shadow(tmp_path)
    vm = await _create(host, shadow_root=shadow)
    calls: list[Path] = []

    def _refuse(path: Path) -> None:
        calls.append(path)
        raise PermissionError("denied")

    monkeypatch.setattr("runner._vm.handle.shutil.rmtree", _refuse)

    with caplog.at_level(logging.WARNING, logger="runner._vm.handle"):
        await vm.destroy(force=True)
        await vm.destroy(force=True)

    assert calls == [shadow]
    assert vm.shadow_root is None
    [record] = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert record.exc_info is not None
    assert record.vm == "call-a"


async def test_a_looked_up_vm_refuses_exec_shell_and_detach(
    host: VmHost, fake_sdk: FakeSandboxSDK
) -> None:
    await fake_sdk.create("run-x", labels={LABEL_KIND: KIND_RUN}, workdir="/w")
    vm = await host.get("run-x")
    assert vm is not None

    with pytest.raises(TypeError, match="looked up"):
        await vm.exec_stream("true", [], cwd="/w", timeout=1)
    with pytest.raises(TypeError, match="looked up"):
        await vm.shell("true", cwd="/w", timeout=1)
    with pytest.raises(TypeError, match="looked up"):
        await vm.detach()


async def test_destroy_twice_releases_the_slot_once(
    host: VmHost, fake_sdk: FakeSandboxSDK
) -> None:
    del fake_sdk
    vm = await _create(host)
    await host.cap.reserve("call-a", wait=0, busy=VmBusyError)

    await vm.destroy(force=True)
    await vm.destroy(force=True)

    assert host.cap._reserved == {"call-a": 1}


async def test_detach_releases_the_slot_and_detaches_the_sandbox(
    host: VmHost, fake_sdk: FakeSandboxSDK
) -> None:
    vm = await _create(host)

    await vm.detach()

    assert fake_sdk.handles["call-a"].detached is True
    assert host.cap._reserved == {}
    await vm.destroy(force=True)
    assert host.cap._reserved == {}


async def test_a_looked_up_vm_releases_nothing_on_destroy(
    host: VmHost, fake_sdk: FakeSandboxSDK
) -> None:
    await fake_sdk.create("run-x", labels={LABEL_KIND: KIND_RUN}, workdir="/w")
    await host.cap.reserve("other", wait=0, busy=VmBusyError)
    vm = await host.get("run-x")
    assert vm is not None

    await vm.destroy(force=True)

    assert host.cap._reserved == {"other": 1}
    assert "run-x" not in fake_sdk.handles


async def test_a_looked_up_vm_reads_status_labels_and_workdir_from_the_sdk(
    host: VmHost, fake_sdk: FakeSandboxSDK
) -> None:
    labels = {LABEL_KIND: KIND_RUN, "pypsa-app.job": "j"}
    handle = await fake_sdk.create("run-j", labels=labels, workdir="/w/j")
    handle.vm_status = SandboxStatus.CRASHED

    vm = await host.get("run-j")

    assert vm is not None
    assert vm.name == "run-j"
    assert vm.labels == labels
    assert vm.workdir == "/w/j"
    assert await vm.status() == SandboxStatus.CRASHED
    assert await vm.live() is False
    assert vm.shadow_root is None


async def test_a_created_ephemeral_vm_reads_live_then_stopped_after_its_own_stop(
    host: VmHost, fake_sdk: FakeSandboxSDK, tmp_path: Path
) -> None:
    shadow = _shadow(tmp_path)
    vm = await _create(host, shadow_root=shadow)
    assert fake_sdk.handles["call-a"].vm_ephemeral is True

    assert await vm.status() == SandboxStatus.RUNNING
    assert await vm.live() is True
    assert vm.labels == {LABEL_KIND: KIND_CALL}
    assert vm.workdir == "/work"
    assert vm.shadow_root == shadow

    await vm.stop(timeout=5)

    assert "call-a" not in fake_sdk.handles
    assert await vm.status() == SandboxStatus.STOPPED
    assert await vm.live() is False


async def test_status_follows_a_vm_that_ends_without_this_vm_stopping_it(
    host: VmHost, fake_sdk: FakeSandboxSDK
) -> None:
    vm = await _create(host)

    fake_sdk.set_status("call-a", SandboxStatus.CRASHED)
    assert await vm.status() == SandboxStatus.CRASHED

    del fake_sdk.handles["call-a"]
    assert await vm.status() == SandboxStatus.STOPPED


async def test_status_propagates_a_replaced_name(
    host: VmHost, fake_sdk: FakeSandboxSDK
) -> None:
    vm = await _create(host)
    del fake_sdk.handles["call-a"]
    await fake_sdk.create("call-a")

    with pytest.raises(SandboxReplacedError):
        await vm.status()


async def test_a_stop_that_raises_leaves_the_vm_running(
    host: VmHost, fake_sdk: FakeSandboxSDK
) -> None:
    vm = await _create(host)
    fake_sdk.handles["call-a"].stop_error = StopTimeoutError("slow")

    with pytest.raises(StopTimeoutError):
        await vm.stop(timeout=5)

    assert await vm.live() is True


async def test_kill_marks_the_vm_stopped(
    host: VmHost, fake_sdk: FakeSandboxSDK
) -> None:
    vm = await _create(host)
    sandbox = fake_sdk.handles["call-a"]

    await vm.kill(timeout=5)

    assert sandbox.kill_calls == 1
    assert await vm.live() is False


async def test_exec_stream_returns_a_vm_exec_over_the_handles_events(
    host: VmHost, fake_sdk: FakeSandboxSDK
) -> None:
    fake_sdk.exec_events = [
        FakeExecEvent(ExecEventType.STDOUT, data=b"hi\n"),
        FakeExecEvent(ExecEventType.EXITED, code=0),
    ]
    vm = await _create(host)

    run = await vm.exec_stream("echo", ["hi"], cwd="/work", timeout=30)

    assert isinstance(run, VmExec)
    events = [event async for event in run]
    assert [(e.event_type, e.data, e.code) for e in events] == [
        (ExecEventType.STDOUT, b"hi\n", None),
        (ExecEventType.EXITED, None, 0),
    ]
    [call] = fake_sdk.handles["call-a"].exec_calls
    assert (call["cmd"], call["args"], call["cwd"], call["timeout"]) == (
        "echo",
        ["hi"],
        "/work",
        30,
    )


async def test_shell_reaches_the_guest(host: VmHost, fake_sdk: FakeSandboxSDK) -> None:
    vm = await _create(host)

    await vm.shell("true", cwd="/work", timeout=30)

    handle = fake_sdk.handles["call-a"]
    assert handle.shell_calls == [{"command": "true", "cwd": "/work", "timeout": 30}]


@pytest.mark.parametrize("command", ["exec_stream", "shell"])
async def test_a_kill_racing_a_command_never_leaves_the_vm_running(
    host: VmHost,
    fake_sdk: FakeSandboxSDK,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
) -> None:
    """The kill lands after the command saw `RUNNING` and before it starts."""
    # A command only restarts a VM that outlives its stop.
    vm = await _create(host, ephemeral=False)
    other = await host.get("call-a")
    assert other is not None
    sandbox = fake_sdk.handles["call-a"]
    real_status = sandbox.status
    checked, go_on = asyncio.Event(), asyncio.Event()

    async def _slow_status() -> SandboxStatus:
        status = await real_status()
        checked.set()
        await go_on.wait()
        return status

    monkeypatch.setattr(sandbox, "status", _slow_status)
    run = (
        vm.exec_stream("true", [], cwd="/work", timeout=30)
        if command == "exec_stream"
        else vm.shell("true", cwd="/work", timeout=30)
    )
    started = asyncio.create_task(run)
    await asyncio.wait_for(checked.wait(), timeout=5)
    killed = asyncio.create_task(other.kill(timeout=5))
    # Long enough for an unguarded kill to finish.
    await asyncio.wait({killed}, timeout=0.05)
    go_on.set()
    await asyncio.gather(started, killed)

    assert sandbox.kill_calls == 1
    assert sandbox.vm_status == SandboxStatus.STOPPED


async def test_a_long_shell_script_does_not_delay_a_kill(
    host: VmHost, fake_sdk: FakeSandboxSDK, monkeypatch: pytest.MonkeyPatch
) -> None:
    vm = await _create(host)
    other = await host.get("call-a")
    assert other is not None
    collecting, finish = asyncio.Event(), asyncio.Event()

    async def _slow_collect(self: FakeExecHandle) -> None:
        del self
        collecting.set()
        await finish.wait()

    monkeypatch.setattr(FakeExecHandle, "collect", _slow_collect)
    script = asyncio.create_task(vm.shell("sleep 60", cwd="/work", timeout=90))
    await asyncio.wait_for(collecting.wait(), timeout=5)

    await asyncio.wait_for(other.kill(timeout=5), timeout=5)

    assert not script.done()
    finish.set()
    await script


async def test_a_shell_script_the_guest_never_ends_times_out(
    host: VmHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    vm = await _create(host)

    async def _hang(self: FakeExecHandle) -> None:
        del self
        await asyncio.Event().wait()

    monkeypatch.setattr(FakeExecHandle, "collect", _hang)

    with pytest.raises(ExecTimeoutError):
        await asyncio.wait_for(vm.shell("true", cwd="/work", timeout=0.01), timeout=5)
