"""One started `VmHost` per leg, the same `VmHost`/`Vm` operations on both.

The `fake` leg runs everywhere over `tests/support/fakes/sdk.py`, the
`kvm`-marked `real` leg runs the same cases against the SDK, so a case failing
only on `real` is a lie in the fake.
"""

from __future__ import annotations

import contextlib
import uuid
from typing import TYPE_CHECKING

import pytest
from microsandbox import (
    ExecEventType,
    MicrosandboxError,
    SandboxNotFoundError,
    SandboxNotRunningError,
    SandboxStatus,
)

from runner._errors import VmBusyError
from runner._vm.host import LABEL_KIND, VmCap, VmHost
from runner._vm.mounts import STOP_TIMEOUT
from tests.support.fakes.sdk import install_fake_sdk

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable
    from pathlib import Path

    from microsandbox import ExecEvent

    from runner._vm import VmSettings
    from runner._vm.handle import Vm

KIND = "fidelity"
GUEST_DIR = "/tmp"


@pytest.fixture(params=["fake", pytest.param("real", marks=pytest.mark.kvm)])
async def host(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    vm_settings: Callable[..., VmSettings],
) -> VmHost:
    """A started `VmHost`, over the fake SDK or the real one."""
    if request.param == "fake":
        install_fake_sdk(monkeypatch)
        settings = vm_settings()
    else:
        guest_image: str = request.getfixturevalue("guest_image")
        sizing = {"cpus": 1, "memory_mib": 1024}
        settings = vm_settings(
            image=guest_image,
            **{
                f"{job}_{key}": value
                for job in ("tool", "dryrun", "install", "run")
                for key, value in sizing.items()
            },
        )
    (tmp_path / "pixi").mkdir(exist_ok=True)
    vm_host = VmHost(settings, VmCap(2, 0.5))
    await vm_host.start()
    return vm_host


async def _boot(host: VmHost, *, detached: bool) -> Vm:
    """A `tool` VM labelled for this suite, kept after its stop when `detached`."""
    return await host.create(
        f"fidelity-{uuid.uuid4().hex[:12]}",
        "tool",
        workdir=GUEST_DIR,
        mounts={},
        ephemeral=not detached,
        detached=detached,
        labels={LABEL_KIND: KIND},
        max_duration=300,
        busy=VmBusyError,
        wait=5,
    )


@pytest.fixture
async def vm(host: VmHost) -> AsyncIterator[Vm]:
    """A fresh ephemeral VM, destroyed at teardown."""
    created = await _boot(host, detached=False)
    try:
        yield created
    finally:
        with contextlib.suppress(MicrosandboxError):
            await created.destroy(force=True)


@pytest.fixture
async def detached_vm(host: VmHost) -> AsyncIterator[Vm]:
    """A fresh detached VM the SDK still knows once stopped, destroyed at teardown."""
    created = await _boot(host, detached=True)
    try:
        yield created
    finally:
        with contextlib.suppress(MicrosandboxError):
            await created.destroy(force=True)


async def _status_in_sdk(host: VmHost, name: str) -> SandboxStatus:
    """The status through a fresh lookup, which no earlier `Vm` can have tracked."""
    found = await host.get(name)
    assert found is not None
    return await found.status()


async def _run(vm: Vm, cmd: str, args: list[str]) -> list[ExecEvent]:
    handle = await vm.exec_stream(cmd, args, cwd=GUEST_DIR, timeout=30)
    return [event async for event in handle]


async def test_a_created_vm_is_listed_by_kind_with_its_labels_and_workdir_and_live(
    host: VmHost, vm: Vm
) -> None:
    attached = {listed.name: listed for listed in await host.attached(KIND)}

    assert vm.name in attached
    assert attached[vm.name].labels == {LABEL_KIND: KIND}
    assert attached[vm.name].workdir == GUEST_DIR
    assert await attached[vm.name].live() is True


async def test_exec_stream_yields_stdout_stderr_then_the_exit_code(vm: Vm) -> None:
    events = await _run(vm, "/bin/sh", ["-c", "echo out; echo err 1>&2; exit 3"])

    stdout = b"".join(
        e.data for e in events if e.event_type == ExecEventType.STDOUT and e.data
    )
    stderr = b"".join(
        e.data for e in events if e.event_type == ExecEventType.STDERR and e.data
    )
    assert stdout == b"out\n"
    assert stderr == b"err\n"
    assert events[-1].event_type == ExecEventType.EXITED
    assert events[-1].code == 3


async def test_a_missing_binary_ends_in_a_failed_event_with_data(vm: Vm) -> None:
    events = await _run(vm, "/no/such/binary", [])

    assert events[-1].event_type == ExecEventType.FAILED
    assert events[-1].data


async def test_shell_returns_for_a_command_that_succeeds(vm: Vm) -> None:
    await vm.shell("exit 0", cwd=GUEST_DIR, timeout=30)


async def test_a_file_the_guest_shell_writes_is_read_back_by_cat(vm: Vm) -> None:
    directory = f"{GUEST_DIR}/{vm.name}"
    path = f"{directory}/note.txt"

    script = f"mkdir {directory}; echo hello fidelity > {path}"
    written = await _run(vm, "/bin/sh", ["-c", script])
    events = await _run(vm, "cat", [path])

    assert written[-1].event_type == ExecEventType.EXITED
    assert written[-1].code == 0

    stdout = b"".join(
        e.data for e in events if e.event_type == ExecEventType.STDOUT and e.data
    )
    assert stdout == b"hello fidelity\n"
    assert events[-1].event_type == ExecEventType.EXITED
    assert events[-1].code == 0


async def test_stop_leaves_get_reporting_a_dead_or_absent_vm(
    host: VmHost, vm: Vm
) -> None:
    await vm.stop(timeout=STOP_TIMEOUT)

    found = await host.get(vm.name)
    assert found is None or await found.live() is False


async def test_kill_leaves_get_reporting_a_dead_or_absent_vm(
    host: VmHost, vm: Vm
) -> None:
    await vm.kill(timeout=STOP_TIMEOUT)

    found = await host.get(vm.name)
    assert found is None or await found.live() is False


async def test_destroy_force_removes_the_vm(host: VmHost, vm: Vm) -> None:
    await vm.destroy(force=True)

    assert await host.get(vm.name) is None


async def test_a_looked_up_stopped_vm_refuses_a_command_and_stays_stopped(
    host: VmHost, detached_vm: Vm
) -> None:
    await detached_vm.stop(timeout=STOP_TIMEOUT)
    found = await host.get(detached_vm.name)
    assert found is not None

    with pytest.raises(TypeError, match="looked up"):
        await found.exec_stream("true", [], cwd=GUEST_DIR, timeout=30)
    with pytest.raises(TypeError, match="looked up"):
        await found.shell("true", cwd=GUEST_DIR, timeout=30)

    assert await _status_in_sdk(host, detached_vm.name) == SandboxStatus.STOPPED


async def test_a_created_vm_stopped_through_another_handle_refuses_a_command(
    host: VmHost, detached_vm: Vm
) -> None:
    other = await host.get(detached_vm.name)
    assert other is not None
    await other.stop(timeout=STOP_TIMEOUT)

    with pytest.raises(SandboxNotRunningError):
        await detached_vm.exec_stream("true", [], cwd=GUEST_DIR, timeout=30)
    with pytest.raises(SandboxNotRunningError):
        await detached_vm.shell("true", cwd=GUEST_DIR, timeout=30)

    assert await _status_in_sdk(host, detached_vm.name) == SandboxStatus.STOPPED


async def test_the_sdk_refuses_a_command_on_a_stopped_ephemeral_vm(vm: Vm) -> None:
    await vm.stop(timeout=STOP_TIMEOUT)

    # Past `Vm`, whose own check refuses first.
    with pytest.raises(SandboxNotFoundError):
        await vm._sandbox.exec_stream("true", [], cwd=GUEST_DIR, timeout=30)
