"""The one fake microsandbox SDK for the `runner._vm` suites.

`FakeSandbox` stands in for the SDK's `Sandbox`, the one handle for a created and
a looked-up VM. As in the SDK, a command on a stopped VM starts it again, and an
ephemeral VM is gone after its stop. `test_fake_fidelity.py` holds the fake to the
real SDK. `install_fake_sdk` binds the fakes to the names `runner._vm` imports
from `microsandbox`, real SDK types staying real.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from microsandbox import (
    ExecEventType,
    ImageNotFoundError,
    MicrosandboxError,
    PullPolicy,
    SandboxAlreadyExistsError,
    SandboxNotFoundError,
    SandboxReplacedError,
    SandboxStatus,
)

from runner._vm.image import PreparedImage

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    import pytest


class FakeExecEvent:
    """Stand-in for the SDK's `ExecEvent`."""

    def __init__(
        self,
        event_type: ExecEventType,
        data: bytes | None = None,
        code: int | None = None,
    ) -> None:
        self.event_type = event_type
        self.data = data
        self.code = code
        self.pid = None


class FakeExecHandle:
    """Stand-in for the SDK's `ExecHandle`, async-iterable over `events` or collected."""

    def __init__(self, events: list[FakeExecEvent]) -> None:
        self._events = list(events)
        self.kill_calls = 0

    def __aiter__(self) -> AsyncIterator[FakeExecEvent]:
        return self._iter()

    async def _iter(self) -> AsyncIterator[FakeExecEvent]:
        for event in self._events:
            yield event

    async def collect(self) -> None:
        """Drain the events, the output going unread by `runner._vm`."""
        async for _ in self:
            pass

    async def kill(self) -> None:
        self.kill_calls += 1


def _simulate(handle: FakeSandbox, cmd: str, args: list[str]) -> list[FakeExecEvent]:
    """The events of the few commands the fidelity suite runs, a missing binary ending in `FAILED`."""
    events: list[FakeExecEvent] = []
    if cmd in ("/bin/sh", "sh") and args[:1] == ["-c"]:
        code = 0
        for raw in args[1].split(";"):
            part = raw.strip()
            text, redirect, path = part.partition(" > ")
            if text.startswith("echo ") and redirect:
                handle.files[path] = f"{text.removeprefix('echo ')}\n".encode()
            elif part.startswith("echo "):
                body = part.removeprefix("echo ")
                kind = (
                    ExecEventType.STDERR
                    if body.endswith(" 1>&2")
                    else ExecEventType.STDOUT
                )
                text = body.removesuffix(" 1>&2")
                events.append(FakeExecEvent(kind, data=f"{text}\n".encode()))
            elif part.startswith("mkdir "):
                code = 0
            elif part.startswith("exit "):
                code = int(part.removeprefix("exit "))
                break
        events.append(FakeExecEvent(ExecEventType.EXITED, code=code))
    elif cmd in ("cat", "/bin/cat"):
        code = 0
        for path in args:
            data = handle.files.get(path)
            if data is None:
                events.append(
                    FakeExecEvent(ExecEventType.STDERR, data=b"cat: no such file\n")
                )
                code = 1
            else:
                events.append(FakeExecEvent(ExecEventType.STDOUT, data=data))
        events.append(FakeExecEvent(ExecEventType.EXITED, code=code))
    else:
        events.append(
            FakeExecEvent(ExecEventType.FAILED, data=f"no such file: {cmd}".encode())
        )
    return events


class FakeSandbox:
    """Stand-in for `microsandbox.Sandbox`, the VM's state and the calls on it."""

    def __init__(
        self,
        parent: FakeSandboxSDK,
        *,
        name: str,
        status: SandboxStatus,
        labels: dict[str, str] | None = None,
        workdir: str | None = None,
        ephemeral: bool = False,
    ) -> None:
        self._parent = parent
        self.vm_name = name
        self.vm_status = status
        self.vm_labels = dict(labels) if labels else {}
        self.vm_workdir = workdir
        self.vm_ephemeral = ephemeral
        self.status_error: BaseException | None = None
        self.config_error: BaseException | None = None
        self.files: dict[str, bytes] = {}
        self.exec_calls: list[dict[str, Any]] = []
        self.exec_handles: list[FakeExecHandle] = []
        self.shell_calls: list[dict[str, Any]] = []
        self.shell_error: BaseException | None = None
        self.stop_calls = 0
        self.stop_error: BaseException | None = None
        self.kill_calls = 0
        self.destroy_calls = 0
        self.destroy_error: BaseException | None = None
        self.destroy_kwargs: list[dict[str, Any]] = []
        self.detach_error: BaseException | None = None
        self.detached = False

    @property
    def name(self) -> str:
        return self.vm_name

    def _check_known(self) -> None:
        """Raise as the SDK does when this VM is gone or its name was taken over."""
        current = self._parent.handles.get(self.vm_name)
        if current is None:
            msg = f"sandbox not found: {self.vm_name}"
            raise SandboxNotFoundError(msg)
        if current is not self:
            msg = f"sandbox was replaced: {self.vm_name}"
            raise SandboxReplacedError(msg)

    async def status(self) -> SandboxStatus:
        if self.status_error is not None:
            raise self.status_error
        self._check_known()
        return self.vm_status

    async def config(self) -> dict[str, Any]:
        if self.config_error is not None:
            raise self.config_error
        self._check_known()
        return {
            "spec": {
                "labels": dict(self.vm_labels),
                "runtime": {"workdir": self.vm_workdir},
            }
        }

    def _start_for_command(self) -> None:
        """Start a stopped VM the SDK still knows, as it does on any command."""
        self._check_known()
        self.vm_status = SandboxStatus.RUNNING

    def _stopped(self) -> None:
        self.vm_status = SandboxStatus.STOPPED
        if self.vm_ephemeral and self._parent.handles.get(self.vm_name) is self:
            del self._parent.handles[self.vm_name]

    async def exec(
        self,
        cmd: str,
        args: list[str] | None = None,
        **kwargs: Any,
    ) -> None:
        self.exec_calls.append({"cmd": cmd, "args": args, **kwargs})
        self._start_for_command()
        if self._parent.exec_error is not None:
            raise self._parent.exec_error

    async def exec_stream(
        self,
        cmd: str,
        args: list[str] | None = None,
        *,
        cwd: str | None = None,
        timeout: float | None = None,  # noqa: ASYNC109 matches the real SDK's signature
        **kwargs: Any,
    ) -> FakeExecHandle:
        self.exec_calls.append(
            {"cmd": cmd, "args": args, "cwd": cwd, "timeout": timeout, **kwargs}
        )
        self._start_for_command()
        if self._parent.exec_error is not None:
            raise self._parent.exec_error
        events = self._parent.exec_events
        if events is None:
            events = _simulate(self, cmd, list(args or []))
        handle = FakeExecHandle(events)
        self.exec_handles.append(handle)
        return handle

    async def shell_stream(
        self,
        script: str,
        *,
        cwd: str | None = None,
        timeout: float | None = None,  # noqa: ASYNC109 matches the real SDK's signature
        **kwargs: Any,
    ) -> FakeExecHandle:
        del kwargs
        self.shell_calls.append({"command": script, "cwd": cwd, "timeout": timeout})
        self._start_for_command()
        if self.shell_error is not None:
            raise self.shell_error
        handle = FakeExecHandle([FakeExecEvent(ExecEventType.EXITED, code=0)])
        self.exec_handles.append(handle)
        return handle

    async def stop(self, timeout: float | None = None) -> None:  # noqa: ASYNC109 matches the real SDK's signature
        del timeout
        self.stop_calls += 1
        if self.stop_error is not None:
            raise self.stop_error
        self._stopped()

    async def kill(self, timeout: float | None = None) -> None:  # noqa: ASYNC109 matches the real SDK's signature
        del timeout
        self.kill_calls += 1
        self._stopped()

    async def destroy(
        self,
        *,
        force: bool = False,
        timeout: float | None = None,  # noqa: ASYNC109 matches the real SDK's signature
    ) -> None:
        self.destroy_calls += 1
        self.destroy_kwargs.append({"force": force, "timeout": timeout})
        if self.destroy_error is not None:
            raise self.destroy_error
        self.vm_status = SandboxStatus.STOPPED
        if self._parent.handles.get(self.vm_name) is self:
            del self._parent.handles[self.vm_name]

    async def detach(self) -> None:
        if self.detach_error is not None:
            raise self.detach_error
        self.detached = True


class FakeSandboxPage:
    """Stand-in for `SandboxPage`."""

    def __init__(
        self, sandboxes: list[FakeSandbox], next_cursor: str | None = None
    ) -> None:
        self.sandboxes = sandboxes
        self.next_cursor = next_cursor


class FakeSandboxSDK:
    """Stand-in for the static `microsandbox.Sandbox` class.

    `page_size` splits `list_with`'s matches across pages. The switches apply to
    every handle `create` builds afterwards.
    """

    def __init__(self, *, page_size: int | None = None) -> None:
        self.handles: dict[str, FakeSandbox] = {}
        self.create_calls: list[dict[str, Any]] = []
        self.create_error: type[BaseException] | None = None
        self.get_error: BaseException | None = None
        # None simulates the commands `_simulate` knows, a list answers every exec_stream.
        self.exec_events: list[FakeExecEvent] | None = None
        self.exec_error: BaseException | None = None
        self.shell_error: BaseException | None = None
        self.detach_error: BaseException | None = None
        self.page_size = page_size
        self.list_with_cursors: list[str | None] = []
        self.image: FakeImage | None = None

    def set_status(self, name: str, status: SandboxStatus) -> None:
        """Move the VM `name` to `status`, as the host's own lifecycle would."""
        self.handles[name].vm_status = status

    async def create(self, name: str, **kwargs: Any) -> FakeSandbox:
        self.create_calls.append({"name": name, **kwargs})
        if name in self.handles:
            msg = f"sandbox already exists: {name}"
            raise SandboxAlreadyExistsError(msg)
        max_duration = kwargs.get("max_duration")
        if max_duration is not None and max_duration != int(max_duration):
            msg = "max_duration must be a whole number of seconds"
            raise ValueError(msg)
        if self.create_error is not None:
            raise self.create_error("boom")
        handle = FakeSandbox(
            self,
            name=name,
            status=SandboxStatus.RUNNING,
            labels=kwargs.get("labels"),
            workdir=kwargs.get("workdir"),
            ephemeral=kwargs.get("ephemeral", False),
        )
        handle.shell_error = self.shell_error
        handle.detach_error = self.detach_error
        self.handles[name] = handle
        return handle

    async def get(self, name: str) -> FakeSandbox:
        if self.get_error is not None:
            raise self.get_error
        sandbox = self.handles.get(name)
        if sandbox is None:
            msg = f"sandbox not found: {name}"
            raise SandboxNotFoundError(msg)
        return sandbox

    async def list_with(
        self,
        *,
        cursor: str | None = None,
        limit: int | None = None,
        labels: dict[str, str] | None = None,
    ) -> FakeSandboxPage:
        del limit
        self.list_with_cursors.append(cursor)
        matching = sorted(
            (
                h
                for h in self.handles.values()
                if labels is None
                or all(h.vm_labels.get(k) == v for k, v in labels.items())
            ),
            key=lambda h: h.vm_name,
        )
        # A name cursor, so destroying handles between pages cannot skip or repeat entries.
        if cursor is not None:
            matching = [h for h in matching if h.vm_name > cursor]
        if self.page_size is None:
            return FakeSandboxPage(matching)
        page_items = matching[: self.page_size]
        next_cursor = page_items[-1].vm_name if len(matching) > self.page_size else None
        return FakeSandboxPage(page_items, next_cursor=next_cursor)


class FakeImageHandle:
    """Stand-in for `ImageHandle`."""

    def __init__(self, manifest_digest: str | None) -> None:
        self.manifest_digest = manifest_digest


class FakeImage:
    """Stand-in for `microsandbox.Image`, the statics `runner._vm` uses."""

    def __init__(
        self,
        digest: str | None = "sha256:deadbeef",
        fail_get: bool = False,  # noqa: FBT001, FBT002 mirrors the interface the suites construct it with
        fail_get_not_found: bool = False,  # noqa: FBT001, FBT002
        fail_load: bool = False,  # noqa: FBT001, FBT002
    ) -> None:
        self.digest = digest
        self.fail_get = fail_get
        self.fail_get_not_found = fail_get_not_found
        self.fail_load = fail_load
        self.load_calls: list[dict[str, Any]] = []
        self.get_calls: list[str] = []
        self.oci_calls: list[str] = []
        self.oci_root_disks: list[Any] = []

    async def load(self, input_path: str, *, tag: str | None = None) -> list[Any]:
        self.load_calls.append({"input_path": input_path, "tag": tag})
        if self.fail_load:
            msg = "load failed"
            raise MicrosandboxError(msg)
        return [FakeImageHandle(self.digest)]

    async def get(self, reference: str) -> FakeImageHandle:
        self.get_calls.append(reference)
        if self.fail_get_not_found:
            msg = "Image reference could not be resolved"
            raise ImageNotFoundError(msg)
        if self.fail_get:
            msg = "digest lookup failed"
            raise MicrosandboxError(msg)
        return FakeImageHandle(self.digest)

    def oci(
        self,
        reference: str,
        *,
        root_disk: Any = None,
        upper_size_mib: int | None = None,
    ) -> str:
        del upper_size_mib
        self.oci_calls.append(reference)
        self.oci_root_disks.append(root_disk)
        return f"oci:{reference}"


def fake_prepared_image(
    ref: str = "ghcr.io/example/guest:latest",
    pull_policy: PullPolicy = PullPolicy.IF_MISSING,
    digest: str | None = "sha256:deadbeef",
) -> PreparedImage:
    """A `PreparedImage` for tests that skip `prepare_image`."""
    return PreparedImage(ref=ref, pull_policy=pull_policy, digest=digest)


def install_fake_sdk(
    monkeypatch: pytest.MonkeyPatch,
    *,
    sdk: FakeSandboxSDK | None = None,
    image: FakeImage | None = None,
) -> FakeSandboxSDK:
    """Bind the fakes to every SDK name `runner._vm` imports and silence the host check."""
    sdk = sdk or FakeSandboxSDK()
    image = image or FakeImage()
    sdk.image = image
    monkeypatch.setattr("runner._vm.host.Sandbox", sdk)
    monkeypatch.setattr("runner._vm.image.Sandbox", sdk)
    monkeypatch.setattr("runner._vm.host.Image", image)
    monkeypatch.setattr("runner._vm.image.Image", image)
    monkeypatch.setattr("runner._vm.host.check_vm_host", lambda: None)
    return sdk
