"""`ShellBackend` over `FakeTransport`, exercises its transport-agnostic paths.

Every scenario that needs to control exactly what a fake process does under
termination (stays alive through a liveness poll, dies at once) gets its own
tiny `FakeTransport` subclass local to this file, rather than teaching the
shared `FakeTransport` more tricks than the rest of the suite needs.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from typing import TYPE_CHECKING, Any

import pytest

from runner import _control as control
from runner._backend import (
    ShellBackend,
    build_backend,
    cut_chunk,
)
from runner._config import RunnerConfig
from runner._errors import (
    JobNotFoundError,
    LaunchError,
    LocalRunsDisabledError,
    RunnerBusyError,
    TransportError,
    WorkdirBusyError,
)
from runner._models import JobCreate
from runner._runstate import (
    HEARTBEAT_STALE,
    REASON_NEVER_STARTED,
    REASON_UNREADABLE_EXIT,
)
from runner.calls._envstore import EnvRef
from runner.pixi import PixiLayout
from runner.plugin import LOGGER_PACKAGE, STORAGE_PACKAGE, plugin_files
from runner.sitetier import storage_prefix_path
from tests.support.fakes.transport import FakeTransport, make_vm_health
from tests.support.timing import FakeClock
from tests.support.waiting import let_run

if TYPE_CHECKING:
    from pathlib import Path

    from runner._control import Stream

WORKDIR = "/work/project"
JOB_ID = "job-1"
SIBLING_ID = "job-0"


def _config(**overrides: object) -> RunnerConfig:
    # Most of this file's scenarios exercise `create`/`cancel`/`delete`, which
    # need runs enabled; `TestLocalRunsDisabled` overrides `local_runtime`
    # back to the real default to exercise the refusal itself.
    overrides.setdefault("local_runtime", "unsafe-process")
    return RunnerConfig(**overrides)


def _marker(job_id: str = JOB_ID, *, workdir: str = WORKDIR) -> str:
    return str(control.control_file(workdir, job_id, control.RUN_SCRIPT))


def _pid_path(job_id: str = JOB_ID) -> str:
    return str(control.control_file(WORKDIR, job_id, control.PID_FILE))


def _exit_path(job_id: str = JOB_ID) -> str:
    return str(control.control_file(WORKDIR, job_id, control.EXIT_FILE))


def _heartbeat_path(job_id: str = JOB_ID) -> str:
    return str(control.control_file(WORKDIR, job_id, control.HEARTBEAT_FILE))


def _cancelled_path(job_id: str = JOB_ID) -> str:
    return str(control.control_file(WORKDIR, job_id, control.CANCELLED_FILE))


def _reason_path(job_id: str = JOB_ID) -> str:
    return str(control.control_file(WORKDIR, job_id, control.REASON_FILE))


def _console_path() -> str:
    return str(control.control_file(WORKDIR, JOB_ID, control.CONSOLE_LOG))


def _events_path() -> str:
    return str(control.control_file(WORKDIR, JOB_ID, control.STREAM_FILES["events"]))


class _Recording(FakeTransport):
    """Records the status-derivation probes as `(method, path-or-job_id)`."""

    def __init__(self, **kwargs: bool) -> None:
        super().__init__(**kwargs)
        self.calls: list[tuple[str, str]] = []

    async def read_range(self, path: str, offset: int, limit: int) -> bytes:
        self.calls.append(("read_range", path))
        return await super().read_range(path, offset, limit)

    async def file_size(self, path: str) -> int | None:
        self.calls.append(("file_size", path))
        return await super().file_size(path)

    async def age(self, path: str) -> float | None:
        self.calls.append(("age", path))
        return await super().age(path)

    async def is_alive(self, job_id: str, workdir: str) -> bool:
        self.calls.append(("is_alive", job_id))
        return await super().is_alive(job_id, workdir)

    async def release(self, job_id: str, workdir: str) -> None:
        self.calls.append(("release", job_id))
        await super().release(job_id, workdir)


class _FailsOnceTransport(FakeTransport):
    """Fails the first spawn or marker/private write, then lets a retried `create` through."""

    def __init__(self, fails: str, *, cleanup_fails: bool = False) -> None:
        super().__init__(live_on_spawn=True)
        self._fails = fails
        self._cleanup_fails = cleanup_fails
        self.failed = False

    def _fail_once(self, *, hit: bool, error: Exception) -> None:
        if hit and not self.failed:
            self.failed = True
            raise error

    async def spawn_detached(self, script: str, **kwargs: Any) -> None:
        self._fail_once(hit=self._fails == "spawn", error=RunnerBusyError())
        await super().spawn_detached(script, **kwargs)

    async def write_file(
        self,
        path: str,
        content: str,
        *,
        executable: bool = False,
        private: bool = False,
    ) -> None:
        hit = {"marker": path == _marker(), "private": private}.get(self._fails)
        self._fail_once(hit=bool(hit), error=LaunchError("write boom"))
        await super().write_file(path, content, executable=executable, private=private)

    async def remove_tree(self, path: str) -> None:
        if self._cleanup_fails:
            raise TransportError("transport gone")
        await super().remove_tree(path)


class _HangsOnMarkerTransport(FakeTransport):
    """The marker write never completes; `reached` is set once it is pending."""

    def __init__(self) -> None:
        super().__init__(live_on_spawn=True)
        self.reached = asyncio.Event()

    async def write_file(
        self,
        path: str,
        content: str,
        *,
        executable: bool = False,
        private: bool = False,
    ) -> None:
        if path == _marker():
            self.reached.set()
            await asyncio.Event().wait()
        await super().write_file(path, content, executable=executable, private=private)


class _SlowToDieTransport(FakeTransport):
    """Never dies until a forced `terminate`, which kills it at once."""

    def __init__(self) -> None:
        super().__init__()
        self._dead = False

    async def is_alive(self, job_id: str, workdir: str) -> bool:
        return not self._dead

    async def terminate(
        self, job_id: str, workdir: str, *, force: bool = False
    ) -> bool:
        self.terminated.append((job_id, force))
        if force:
            self._dead = True
        return True


class _CountingSlowToDieTransport(_SlowToDieTransport):
    """Counts liveness probes made after the first soft `terminate`, and
    advances `clock` by `probe_cost` on each of them."""

    def __init__(self, clock: FakeClock, probe_cost: float = 0.0) -> None:
        super().__init__()
        self.clock = clock
        self.probe_cost = probe_cost
        self.probes = 0
        self.soft_at: float | None = None
        self.forced_at: float | None = None
        self.probes_before_force: int | None = None

    async def is_alive(self, job_id: str, workdir: str) -> bool:
        if self.soft_at is not None:
            self.probes += 1
            self.clock.now += self.probe_cost
        return await super().is_alive(job_id, workdir)

    async def terminate(
        self, job_id: str, workdir: str, *, force: bool = False
    ) -> bool:
        if force:
            self.forced_at = self.clock.now
            self.probes_before_force = self.probes
        elif self.soft_at is None:
            self.soft_at = self.clock.now
        return await super().terminate(job_id, workdir, force=force)


class _StubbornStop(FakeTransport):
    """The stop of a job cannot be confirmed."""

    async def confirm_stopped(self, job_id: str, workdir: str) -> None:
        raise TransportError("cannot confirm")


class _RecordsStops(FakeTransport):
    """Records each confirmed stop, and whether the run script was still there."""

    def __init__(self, **kwargs: bool) -> None:
        super().__init__(**kwargs)
        self.stops: list[tuple[str, bool]] = []

    async def confirm_stopped(self, job_id: str, workdir: str) -> None:
        self.stops.append((job_id, _marker(job_id) in self.files))


class _UnreadableExit(FakeTransport):
    """The exit file cannot be read."""

    async def read_range(self, path: str, offset: int, limit: int) -> bytes:
        if path == _exit_path():
            raise TransportError("is a directory")
        return await super().read_range(path, offset, limit)


class _UnwritableCancelled(FakeTransport):
    """The `cancelled` marker cannot be written."""

    async def write_file(
        self,
        path: str,
        content: str,
        *,
        executable: bool = False,
        private: bool = False,
    ) -> None:
        if path == _cancelled_path():
            raise TransportError("is a directory")
        await super().write_file(path, content, executable=executable, private=private)


class _HangsOnSpawn(_RecordsStops):
    """`spawn_detached` boots the job and never returns."""

    def __init__(self) -> None:
        super().__init__(live_on_spawn=True)
        self.reached = asyncio.Event()

    async def spawn_detached(self, script: str, **kwargs: Any) -> None:
        await super().spawn_detached(script, **kwargs)
        self.reached.set()
        await asyncio.Event().wait()


class _SpawnsDuringStatus(FakeTransport):
    """The spawn returns while a `status` call is checking for the run script."""

    def __init__(self) -> None:
        super().__init__(live_on_spawn=True)
        self.reached = asyncio.Event()
        self.release = asyncio.Event()

    async def spawn_detached(self, script: str, **kwargs: Any) -> None:
        await super().spawn_detached(script, **kwargs)
        self.reached.set()
        await self.release.wait()

    async def file_size(self, path: str) -> int | None:
        size = await super().file_size(path)
        if self.reached.is_set() and not self.release.is_set():
            self.release.set()
            await let_run()
        return size


class _SpawnFails(_RecordsStops):
    """The spawn fails, and so may the confirmation of its stop."""

    def __init__(self, *, stop_fails: bool = False) -> None:
        super().__init__()
        self._stop_fails = stop_fails

    async def spawn_detached(self, script: str, **kwargs: Any) -> None:
        raise LaunchError("spawn boom")

    async def confirm_stopped(self, job_id: str, workdir: str) -> None:
        await super().confirm_stopped(job_id, workdir)
        if self._stop_fails:
            raise TransportError("cannot confirm")


class _SlowCleanup(FakeTransport):
    """The spawn fails and the removal that follows waits for `release_cleanup`."""

    def __init__(self) -> None:
        super().__init__()
        self.cleaning = asyncio.Event()
        self.release_cleanup = asyncio.Event()

    async def spawn_detached(self, script: str, **kwargs: Any) -> None:
        raise LaunchError("spawn boom")

    async def remove_tree(self, path: str) -> None:
        self.cleaning.set()
        await self.release_cleanup.wait()
        await super().remove_tree(path)


class _FixedEnvs:
    async def ensure_env(self, workdir: str) -> EnvRef:
        return EnvRef(hash="h", manifest_path="/store/h/pixi.toml")


class _FailingEnvs:
    async def ensure_env(self, workdir: str) -> EnvRef:
        raise LaunchError("env boom")


def _control_files(transport: FakeTransport) -> list[str]:
    cdir = str(control.control_dir(WORKDIR, JOB_ID))
    return [key for key in transport.files if key.startswith(cdir)]


class TestCreate:
    async def test_script_uses_the_store_manifest_when_there_is_a_store(self) -> None:
        transport = FakeTransport(live_on_spawn=True)
        backend = ShellBackend(transport, _config(), _FixedEnvs())

        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        script = transport.files[_marker()].decode()
        assert "--manifest-path /store/h/pixi.toml --no-install" in script

    async def test_launch_without_a_checkout_reports_the_handed_commit(
        self, tmp_path: Path
    ) -> None:
        transport = FakeTransport(live_on_spawn=True)
        backend = ShellBackend(transport, _config())
        spec = JobCreate(workdir_path=str(tmp_path), git_sha="a" * 40)

        status, created = await backend.create(JOB_ID, spec)

        assert created is True
        assert status.git_sha == "a" * 40
        assert not any("git" in c.split() for c in transport.commands)

    async def test_launch_without_a_commit_reports_none(self) -> None:
        transport = FakeTransport(live_on_spawn=True)
        backend = ShellBackend(transport, _config())

        status, _ = await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        assert status.git_sha is None

    async def test_writes_the_plugins_and_the_run_script(self) -> None:
        transport = FakeTransport(live_on_spawn=True)
        backend = ShellBackend(transport, _config())

        await backend.create(
            JOB_ID,
            JobCreate(workdir_path=WORKDIR, git_sha="d" * 40),
        )

        cdir = str(control.control_dir(WORKDIR, JOB_ID))
        expected = {
            *(
                f"{cdir}/{subdir}/{relpath}"
                for package, subdir in (
                    (LOGGER_PACKAGE, control.PLUGIN_DIR),
                    (STORAGE_PACKAGE, control.STORAGE_PLUGIN_DIR),
                )
                for relpath in plugin_files(package)
            ),
            f"{cdir}/{control.RUN_SCRIPT}",
        }
        # `live_on_spawn` also drops a pid file and a heartbeat, `create` writes only the files above.
        assert set(transport.files) == {
            *expected,
            f"{cdir}/{control.PID_FILE}",
            f"{cdir}/{control.HEARTBEAT_FILE}",
        }

    async def test_a_handed_back_job_reports_its_own_token_digest(self) -> None:
        transport = FakeTransport(live_on_spawn=True)
        backend = ShellBackend(transport, _config())
        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR, store_token="old"))

        status, created = await backend.create(
            JOB_ID, JobCreate(workdir_path=WORKDIR, store_token="new")
        )

        assert created is False
        assert status.store_token_digest == hashlib.sha256(b"old").hexdigest()

    async def test_max_duration_seconds_reaches_the_transport(self) -> None:
        """The VM-level lifetime cap lives on `spec.max_duration_seconds`;
        `create` must forward it to `spawn_detached` or the cap is silently
        dead on every backend that acts on it (the microVM transport).
        """
        transport = FakeTransport(live_on_spawn=True)
        backend = ShellBackend(transport, _config())
        spec = JobCreate(workdir_path=WORKDIR, max_duration_seconds=3600)

        await backend.create(JOB_ID, spec)

        [(_, _, _, max_duration)] = transport.spawned
        assert max_duration == 3600

    async def test_workflow_configfile_is_passed_through(self) -> None:
        transport = FakeTransport(live_on_spawn=True)
        backend = ShellBackend(transport, _config())

        await backend.create(
            JOB_ID, JobCreate(workdir_path=WORKDIR, configfile="config/fail.yaml")
        )

        assert "--configfile config/fail.yaml" in transport.files[_marker()].decode()

    @pytest.mark.parametrize(
        "configfile",
        [
            ".pypsa-app/sessions/s1/runs/1/config.yaml",
            ".pypsa-app/sessions/s1/review/config.yaml",
            f".pypsa-app/runs/other/{control.STORE_TOKEN_FILE}",
            "sub/.pypsa-app/project.json",
            f"{WORKDIR}/.pypsa-app/project.json",
        ],
        ids=["study", "review", "token", "nested", "absolute"],
    )
    async def test_an_app_dir_configfile_is_refused(self, configfile: str) -> None:
        """The app dir holds run credentials, so nothing in it is read as a config."""
        transport = FakeTransport(live_on_spawn=True)
        backend = ShellBackend(transport, _config())

        with pytest.raises(LaunchError, match="configfile"):
            await backend.create(
                JOB_ID, JobCreate(workdir_path=WORKDIR, configfile=configfile)
            )

        assert transport.files == {}

    @pytest.mark.parametrize(
        ("transport", "spec", "error"),
        [
            (
                _FailsOnceTransport("marker"),
                JobCreate(workdir_path=WORKDIR),
                LaunchError,
            ),
            (
                _FailsOnceTransport("private"),
                JobCreate(workdir_path=WORKDIR, store_token="tok"),
                LaunchError,
            ),
            (
                _FailsOnceTransport("spawn"),
                JobCreate(workdir_path=WORKDIR),
                RunnerBusyError,
            ),
        ],
        ids=["marker", "store-token", "spawn"],
    )
    async def test_a_failed_launch_leaves_no_control_dir_and_a_retry_relaunches(
        self, transport: _FailsOnceTransport, spec: JobCreate, error: type[Exception]
    ) -> None:
        """A launch that never started must not leave `run.sh` behind, or a retry reports `queued` forever."""
        backend = ShellBackend(transport, _config())

        with pytest.raises(error):
            await backend.create(JOB_ID, spec)

        assert _control_files(transport) == []

        status, created = await backend.create(JOB_ID, spec)

        assert created is True
        assert status.state == "queued"

    async def test_an_env_failure_leaves_no_control_dir_and_a_retry_relaunches(
        self,
    ) -> None:
        transport = FakeTransport(live_on_spawn=True)
        spec = JobCreate(workdir_path=WORKDIR)

        with pytest.raises(LaunchError, match="env boom"):
            await ShellBackend(transport, _config(), _FailingEnvs()).create(
                JOB_ID, spec
            )

        assert _control_files(transport) == []

        status, created = await ShellBackend(transport, _config(), _FixedEnvs()).create(
            JOB_ID, spec
        )

        assert created is True
        assert status.state == "queued"

    async def test_a_failed_cleanup_keeps_the_original_error(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        transport = _FailsOnceTransport("marker", cleanup_fails=True)
        backend = ShellBackend(transport, _config())

        with (
            caplog.at_level(logging.WARNING, logger="runner._backend"),
            pytest.raises(LaunchError, match="write boom"),
        ):
            await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        assert any(
            JOB_ID in record.getMessage() and record.levelno == logging.WARNING
            for record in caplog.records
        )

    async def test_a_cancelled_launch_leaves_no_control_dir(self) -> None:
        transport = _HangsOnMarkerTransport()
        backend = ShellBackend(transport, _config())

        task = asyncio.create_task(
            backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))
        )
        await transport.reached.wait()
        assert _control_files(transport) != []
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task

        assert _control_files(transport) == []


class TestCreateVmCpus:
    @staticmethod
    def _backend() -> ShellBackend:
        transport = FakeTransport(live_on_spawn=True)
        transport.health_report = make_vm_health()
        return ShellBackend(transport, _config())

    async def test_fresh_and_repeated_create_report_vm_cpus(self) -> None:
        backend = self._backend()
        spec = JobCreate(workdir_path=WORKDIR)

        fresh, created = await backend.create(JOB_ID, spec)
        again, created_again = await backend.create(JOB_ID, spec)

        assert (created, created_again) == (True, False)
        assert fresh.vm_cpus == 4
        assert again.vm_cpus == 4

    async def test_create_without_vm_health_reports_none(self) -> None:
        transport = FakeTransport(live_on_spawn=True)
        backend = ShellBackend(transport, _config())

        status, _ = await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        assert status.vm_cpus is None


class TestCreateQueued:
    async def test_returns_queued_without_waiting_for_a_pid(self) -> None:
        transport = _Recording()
        backend = ShellBackend(transport, _config())

        status, created = await backend.create(
            JOB_ID,
            JobCreate(workdir_path=WORKDIR, git_sha="d" * 40),
        )

        assert created is True
        assert (status.state, status.git_sha) == ("queued", "d" * 40)
        assert transport.released == []
        assert _pid_path() not in [target for _, target in transport.calls]

    async def test_stage_runs_after_the_sibling_check_before_any_write(self) -> None:
        events: list[str] = []

        class _Order(FakeTransport):
            async def list_dir(self, path: str) -> list[str]:
                events.append("list_dir")
                return await super().list_dir(path)

            async def stage(self, job_id: str, workdir: str, spec: JobCreate) -> None:
                events.append("stage")
                await super().stage(job_id, workdir, spec)

            async def write_file(
                self,
                path: str,
                content: str,
                *,
                executable: bool = False,
                private: bool = False,
            ) -> None:
                events.append("write_file")
                await super().write_file(
                    path, content, executable=executable, private=private
                )

        transport = _Order()
        backend = ShellBackend(transport, _config())
        spec = JobCreate(workdir_path=WORKDIR)

        await backend.create(JOB_ID, spec)

        assert events.index("list_dir") < events.index("stage")
        assert events.index("stage") < events.index("write_file")
        assert transport.staged == [(JOB_ID, WORKDIR, spec)]


class TestCreateWorkdirBusyGuard:
    @pytest.mark.parametrize("running", [True, False], ids=["running", "queued"])
    async def test_raises_when_a_sibling_job_is_running_or_queued(
        self, *, running: bool
    ) -> None:
        transport = FakeTransport(live_on_spawn=True)
        transport.files[_marker(SIBLING_ID)] = b"#!/bin/bash\n"
        if running:
            transport.touch(_heartbeat_path(SIBLING_ID))
        else:
            transport.alive_jobs.add(SIBLING_ID)
        backend = ShellBackend(transport, _config())

        with pytest.raises(WorkdirBusyError):
            await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        assert _marker() not in transport.files
        assert transport.spawned == []

    @pytest.mark.parametrize("exit_bytes", [b"0", b"garbage"])
    async def test_exited_sibling_is_released_and_create_proceeds(
        self, exit_bytes: bytes
    ) -> None:
        transport = FakeTransport(live_on_spawn=True)
        transport.files[_marker(SIBLING_ID)] = b"#!/bin/bash\n"
        transport.files[_exit_path(SIBLING_ID)] = exit_bytes
        backend = ShellBackend(transport, _config())

        status, created = await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        assert status.job_id == JOB_ID
        assert created is True
        assert SIBLING_ID in transport.released
        assert _marker() in transport.files

    async def test_exited_sibling_scan_reads_no_reason(self) -> None:
        transport = _Recording(live_on_spawn=True)
        transport.files[_marker(SIBLING_ID)] = b"#!/bin/bash\n"
        transport.files[_exit_path(SIBLING_ID)] = b"0"
        backend = ShellBackend(transport, _config())

        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        paths = [target for _, target in transport.calls]
        assert _reason_path(SIBLING_ID) not in paths
        assert paths.count(_marker(SIBLING_ID)) == 1


class TestStatus:
    @pytest.mark.parametrize(
        ("exit_bytes", "heartbeat", "stale", "alive", "cancelled", "expected"),
        [
            (b"3", False, False, False, False, ("exited", 3, None)),
            (b"2", True, False, False, False, ("exited", 2, None)),
            (None, True, False, False, False, ("running", None, None)),
            (None, True, True, False, False, ("exited", None, None)),
            (None, False, False, False, False, ("exited", None, REASON_NEVER_STARTED)),
            (None, False, False, True, False, ("queued", None, None)),
            (None, True, True, True, False, ("queued", None, None)),
            (None, True, False, False, True, ("exited", None, None)),
        ],
        ids=[
            "exit-code",
            "exit-code-beats-fresh-heartbeat",
            "fresh-heartbeat",
            "stale-heartbeat",
            "no-heartbeat-not-alive",
            "no-heartbeat-alive",
            "stale-heartbeat-alive",
            "cancelled-marker-beats-heartbeat",
        ],
    )
    async def test_state_from_the_probe_signals(
        self,
        exit_bytes: bytes | None,
        *,
        heartbeat: bool,
        stale: bool,
        alive: bool,
        cancelled: bool,
        expected: tuple[str, int | None, str | None],
    ) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        if exit_bytes is not None:
            transport.files[_exit_path()] = exit_bytes
        if heartbeat:
            transport.touch(_heartbeat_path())
        if cancelled:
            transport.touch(_cancelled_path())
        transport.now += (HEARTBEAT_STALE + 1) * stale
        if alive:
            transport.alive_jobs.add(JOB_ID)
        backend = ShellBackend(transport, _config())

        status = await backend.status(JOB_ID, WORKDIR)

        assert (status.state, status.exit_code, status.reason) == expected
        assert transport.released == ([JOB_ID] if status.state == "exited" else [])

    async def test_missing_job_raises_not_found(self) -> None:
        backend = ShellBackend(FakeTransport(), _config())

        with pytest.raises(JobNotFoundError):
            await backend.status(JOB_ID, WORKDIR)

    async def test_unreadable_exit_file_is_exited_without_code(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_exit_path()] = b"garbage"
        backend = ShellBackend(transport, _config())

        with caplog.at_level("WARNING", logger="runner._backend"):
            status = await backend.status(JOB_ID, WORKDIR)

        assert status.state == "exited"
        assert status.exit_code is None
        assert status.reason == REASON_UNREADABLE_EXIT
        assert transport.released == [JOB_ID]
        assert JOB_ID in caplog.text
        assert control.EXIT_FILE in caplog.text
        assert "garbage" not in caplog.text

    @pytest.mark.parametrize("forged", [control.CANCELLED_FILE, control.EXIT_FILE])
    async def test_a_held_job_is_running_whatever_its_end_files_say(
        self, forged: str
    ) -> None:
        transport = FakeTransport()
        transport.mark_running(WORKDIR, JOB_ID)
        transport.files[str(control.control_file(WORKDIR, JOB_ID, forged))] = b"0"
        backend = ShellBackend(transport, _config())

        assert (await backend.status(JOB_ID, WORKDIR)).state == "running"

        transport.alive_jobs.clear()
        assert (await backend.status(JOB_ID, WORKDIR)).state == "exited"


class TestStatusProbeOrder:
    """Each derivation probes only what its rule needs, in a fixed order."""

    @staticmethod
    def _head() -> list[tuple[str, str]]:
        return [("file_size", _marker()), ("read_range", _exit_path())]

    @staticmethod
    def _tail_exited() -> list[tuple[str, str]]:
        return [
            ("release", JOB_ID),
            ("read_range", _reason_path()),
        ]

    async def test_exit_file_skips_cancelled_heartbeat_and_liveness(self) -> None:
        transport = _Recording()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_exit_path()] = b"0"

        await ShellBackend(transport, _config()).status(JOB_ID, WORKDIR)

        assert transport.calls == self._head() + self._tail_exited()

    async def test_cancelled_marker_skips_heartbeat_and_liveness(self) -> None:
        transport = _Recording()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.touch(_cancelled_path())

        await ShellBackend(transport, _config()).status(JOB_ID, WORKDIR)

        assert transport.calls == [
            *self._head(),
            ("file_size", _cancelled_path()),
            *self._tail_exited(),
        ]

    async def test_fresh_heartbeat_skips_liveness_release_and_reason(self) -> None:
        transport = _Recording()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.touch(_heartbeat_path())

        await ShellBackend(transport, _config()).status(JOB_ID, WORKDIR)

        assert transport.calls == [
            *self._head(),
            ("file_size", _cancelled_path()),
            ("age", _heartbeat_path()),
        ]

    async def test_stale_heartbeat_and_alive_probes_liveness_without_release(
        self,
    ) -> None:
        transport = _Recording()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.touch(_heartbeat_path())
        transport.now += HEARTBEAT_STALE + 1
        transport.alive_jobs.add(JOB_ID)

        await ShellBackend(transport, _config()).status(JOB_ID, WORKDIR)

        assert transport.calls == [
            *self._head(),
            ("file_size", _cancelled_path()),
            ("age", _heartbeat_path()),
            ("is_alive", JOB_ID),
        ]

    async def test_no_heartbeat_and_dead_probes_everything(self) -> None:
        transport = _Recording()
        transport.files[_marker()] = b"#!/bin/bash\n"

        await ShellBackend(transport, _config()).status(JOB_ID, WORKDIR)

        assert transport.calls == [
            *self._head(),
            ("file_size", _cancelled_path()),
            ("age", _heartbeat_path()),
            ("is_alive", JOB_ID),
            ("read_range", _exit_path()),
            *self._tail_exited(),
        ]

    async def test_exit_file_written_before_liveness_is_read_again(self) -> None:
        # The wrapper wrote its exit file and exited between the first exit
        # read and the liveness check.
        class _ExitsDuringProbe(_Recording):
            async def is_alive(self, job_id: str, workdir: str) -> bool:
                self.files[_exit_path()] = b"1"
                return await super().is_alive(job_id, workdir)

        transport = _ExitsDuringProbe()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_reason_path()] = b"logger unavailable"

        status = await ShellBackend(transport, _config()).status(JOB_ID, WORKDIR)

        assert status.state == "exited"
        assert status.exit_code == 1
        assert status.reason == "logger unavailable"
        assert status.reason != REASON_NEVER_STARTED


_EURO = "€".encode()  # 3 bytes
_TWO = "é".encode()
_FOUR = "😀".encode()


@pytest.mark.parametrize(
    ("raw", "exited", "filled", "stream", "expected"),
    [
        # Exited, short read: everything, invalid tail bytes included.
        (b"a\nb", True, False, "console", b"a\nb"),
        (b"a" + _EURO[:2], True, False, "events", b"a" + _EURO[:2]),
        # Exited, filled: backed off to a character boundary.
        (b"a\nb", True, True, "console", b"a\nb"),
        (b"a" + _TWO[:1], True, True, "console", b"a"),
        (b"a" + _EURO[:2], True, True, "events", b"a"),
        (b"a" + _FOUR[:3], True, True, "console", b"a"),
        (b"a" + _FOUR, True, True, "console", b"a" + _FOUR),
        # Running, newline in the chunk: cut after the last one.
        (b"a\nb\nc", False, False, "console", b"a\nb\n"),
        (b"a\nb\nc", False, True, "console", b"a\nb\n"),
        (b"a\nb\nc", False, False, "events", b"a\nb\n"),
        (b"a\nb\nc", False, True, "events", b"a\nb\n"),
        # Running, no newline: only a full console chunk is emitted.
        (b"abc", False, False, "console", b""),
        (b"abc", False, True, "console", b"abc"),
        (b"abc", False, False, "events", b""),
        (b"abc", False, True, "events", b""),
        (b"a" + _TWO[:1], False, True, "console", b"a"),
        (b"a" + _EURO[:2], False, True, "console", b"a"),
        (b"a" + _FOUR[:3], False, True, "console", b"a"),
        # Nothing to back off to: the chunk comes back unchanged.
        (b"\x80\x80\x80\x80", True, True, "console", b"\x80\x80\x80\x80"),
        (_EURO[:2], True, True, "console", _EURO[:2]),
        (b"", True, False, "console", b""),
    ],
)
def test_cut_chunk(
    *, raw: bytes, exited: bool, filled: bool, stream: Stream, expected: bytes
) -> None:
    assert cut_chunk(raw, exited=exited, filled=filled, stream=stream) == expected


class TestTail:
    @pytest.mark.parametrize(
        ("running", "stream", "content", "limit", "data"),
        [
            (False, "console", b"line one\nline two\n", -1, b""),
            (
                True,
                "console",
                b"line one\nline two\npartial",
                65536,
                b"line one\nline two\n",
            ),
            (True, "console", b"partial", 65536, b""),
            (False, "console", b"line one\npartial", 65536, b"line one\npartial"),
            (True, "console", b"x" * 70000, 65536, b"x" * 65536),
            (
                True,
                "events",
                b"e" * 69999 + b"\nshort\n",
                65536,
                b"e" * 69999 + b"\nshort\n",
            ),
            (True, "events", b"e" * 70000, 65536, b""),
        ],
        ids=[
            "negative-limit-is-clamped",
            "running-cuts-after-the-last-newline",
            "running-holds-back-a-short-partial-line",
            "exited-emits-a-short-read-whole",
            "running-console-delivers-a-full-chunk",
            "running-events-deliver-a-long-line-whole",
            "running-events-hold-back-an-unfinished-long-line",
        ],
    )
    async def test_tail_chunking(
        self, *, running: bool, stream: Stream, content: bytes, limit: int, data: bytes
    ) -> None:
        transport = FakeTransport()
        if running:
            transport.mark_running(WORKDIR, JOB_ID)
        else:
            transport.files[_marker()] = b"#!/bin/bash\n"
            transport.files[_exit_path()] = b"0"
        transport.files[_events_path() if stream == "events" else _console_path()] = (
            content
        )
        backend = ShellBackend(transport, _config())

        tail = await backend.tail(JOB_ID, WORKDIR, stream, 0, limit)

        assert tail.data == data.decode()
        assert tail.next_offset == len(data)

    async def test_exited_job_never_splits_a_character_across_chunks(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_exit_path()] = b"0"
        content = b"a" * 65535 + "€".encode() + b"b"
        transport.files[_console_path()] = content
        backend = ShellBackend(transport, _config())

        first = await backend.tail(JOB_ID, WORKDIR, "console", 0, 65536)
        second = await backend.tail(
            JOB_ID, WORKDIR, "console", first.next_offset, 65536
        )

        assert "\ufffd" not in first.data + second.data
        assert first.data + second.data == content.decode()
        assert second.next_offset == len(content)

    async def test_running_console_never_splits_a_character(self) -> None:
        transport = FakeTransport()
        transport.mark_running(WORKDIR, JOB_ID)
        transport.files[_console_path()] = b"a" * 65535 + "€".encode() + b"b"
        backend = ShellBackend(transport, _config())

        tail = await backend.tail(JOB_ID, WORKDIR, "console", 0, 65536)

        assert "\ufffd" not in tail.data
        assert tail.next_offset == 65535


class TestCancel:
    async def test_instant_transport_gets_ten_polls_before_the_forced_kill(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clock = FakeClock()
        clock.install(monkeypatch, "runner._backend")
        transport = _CountingSlowToDieTransport(clock)
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_pid_path()] = b"999"
        backend = ShellBackend(transport, _config())

        result = await backend.cancel(JOB_ID, WORKDIR)

        assert transport.probes_before_force == 10
        assert transport.terminated == [(JOB_ID, False), (JOB_ID, True)]
        assert result.state == "exited"

    async def test_slow_probe_reaches_the_forced_kill_within_the_budget(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Each probe costs an SSH round trip on slurm-ssh, so the budget is
        wall-clock time, not a count of polls."""
        clock = FakeClock()
        clock.install(monkeypatch, "runner._backend")
        transport = _CountingSlowToDieTransport(clock, probe_cost=2.0)
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_pid_path()] = b"999"
        backend = ShellBackend(transport, _config())

        await backend.cancel(JOB_ID, WORKDIR)

        assert (JOB_ID, True) in transport.terminated
        assert transport.probes_before_force == 2
        assert transport.soft_at is not None
        assert transport.forced_at is not None
        assert transport.forced_at - transport.soft_at <= 5.0 + 0.5

    async def test_writes_the_cancelled_marker_and_reads_exited(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.touch(_heartbeat_path())
        transport.alive_jobs.add(JOB_ID)
        backend = ShellBackend(transport, _config())

        result = await backend.cancel(JOB_ID, WORKDIR)

        assert _cancelled_path() in transport.files
        assert result.state == "exited"
        # A heartbeat the dying wrapper touched after the cancel changes nothing.
        transport.touch(_heartbeat_path())
        assert (await backend.status(JOB_ID, WORKDIR)).state == "exited"

    async def test_pid_appearing_mid_wait_is_signalled(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A wrapper spawned just before the cancel writes its pid late, so
        `terminate` is retried on each poll until it signals something."""
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.alive_jobs.add(JOB_ID)
        polls = 0

        async def _sleep(delay: float) -> None:
            nonlocal polls
            polls += 1
            if polls == 2:
                transport.files[_pid_path()] = b"999"

        async def terminate(job_id: str, workdir: str, *, force: bool = False) -> bool:
            transport.terminated.append((job_id, force))
            if _pid_path() not in transport.files:
                return False
            transport.alive_jobs.discard(job_id)
            return True

        monkeypatch.setattr("runner._backend.asyncio.sleep", _sleep)
        transport.terminate = terminate
        backend = ShellBackend(transport, _config())

        result = await backend.cancel(JOB_ID, WORKDIR)

        assert result.state == "exited"
        assert transport.terminated.count((JOB_ID, False)) >= 2
        assert (JOB_ID, True) not in transport.terminated
        assert not transport.alive_jobs

    async def test_is_a_no_op_once_already_exited(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_exit_path()] = b"0"
        backend = ShellBackend(transport, _config())

        result = await backend.cancel(JOB_ID, WORKDIR)

        assert result.state == "exited"
        assert transport.terminated == []

    async def test_removes_the_storage_prefix_after_a_forced_kill(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        FakeClock().install(monkeypatch, "runner._backend")
        transport = _SlowToDieTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_pid_path()] = b"999"
        site_tier = "/cache"
        prefix = storage_prefix_path(site_tier, JOB_ID)
        transport.files[f"{prefix}/incomplete.marker"] = b"x"
        backend = ShellBackend(transport, _config(site_tier=site_tier))

        await backend.cancel(JOB_ID, WORKDIR)

        assert not any(key.startswith(prefix) for key in transport.files)


class TestDelete:
    async def test_cancels_a_running_job_first(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_pid_path()] = b"123"
        transport.alive_jobs.add(JOB_ID)
        backend = ShellBackend(transport, _config())

        await backend.delete(JOB_ID, WORKDIR)

        assert (JOB_ID, False) in transport.terminated
        assert _marker() not in transport.files
        assert _pid_path() not in transport.files

    async def test_removes_only_the_control_dir(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_exit_path()] = b"0"
        transport.files[f"{WORKDIR}/results/output.txt"] = b"kept"
        backend = ShellBackend(transport, _config())

        await backend.delete(JOB_ID, WORKDIR)

        assert _marker() not in transport.files
        assert f"{WORKDIR}/results/output.txt" in transport.files
        assert JOB_ID in transport.released

    async def test_removes_the_storage_prefix(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_exit_path()] = b"0"
        site_tier = "/cache"
        prefix = storage_prefix_path(site_tier, JOB_ID)
        transport.files[f"{prefix}/leftover"] = b"x"
        backend = ShellBackend(transport, _config(site_tier=site_tier))

        await backend.delete(JOB_ID, WORKDIR)

        assert not any(key.startswith(prefix) for key in transport.files)


class TestStopWithoutControlFiles:
    @pytest.mark.parametrize("verb", ["cancel", "delete"])
    async def test_a_held_job_without_run_sh_is_terminated(self, verb: str) -> None:
        transport = FakeTransport()
        transport.alive_jobs.add(JOB_ID)
        transport.files[_pid_path()] = b"999"
        backend = ShellBackend(transport, _config())

        result = await getattr(backend, verb)(JOB_ID, WORKDIR)

        assert transport.terminated[0] == (JOB_ID, False)
        assert not transport.alive_jobs
        assert _cancelled_path() not in transport.files
        if verb == "cancel":
            assert result.state == "exited"
        else:
            assert JOB_ID in transport.released
            assert _control_files(transport) == []

    async def test_cancel_of_nothing_raises_not_found(self) -> None:
        backend = ShellBackend(FakeTransport(), _config())

        with pytest.raises(JobNotFoundError):
            await backend.cancel(JOB_ID, WORKDIR)

    async def test_delete_of_nothing_removes_the_leftovers_and_raises(self) -> None:
        transport = FakeTransport()
        transport.files[_pid_path()] = b"999"
        backend = ShellBackend(transport, _config())

        with pytest.raises(JobNotFoundError):
            await backend.delete(JOB_ID, WORKDIR)

        assert transport.terminated == []
        assert transport.released == [JOB_ID]
        assert _control_files(transport) == []

    @pytest.mark.parametrize("forged", [control.CANCELLED_FILE, control.EXIT_FILE])
    async def test_a_forged_end_file_does_not_skip_the_stop(self, forged: str) -> None:
        transport = _RecordsStops()
        transport.mark_running(WORKDIR, JOB_ID)
        transport.files[str(control.control_file(WORKDIR, JOB_ID, forged))] = b"0"
        backend = ShellBackend(transport, _config())

        result = await backend.cancel(JOB_ID, WORKDIR)

        assert result.state == "exited"
        assert (JOB_ID, False) in transport.terminated
        assert transport.stops == [(JOB_ID, True)]

    async def test_a_forged_cancelled_file_still_confirms_an_unheld_stop(self) -> None:
        transport = _RecordsStops()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_cancelled_path()] = b""
        backend = ShellBackend(transport, _config())

        await backend.cancel(JOB_ID, WORKDIR)

        assert transport.stops == [(JOB_ID, True)]
        assert transport.terminated == []

    async def test_a_forced_kill_is_confirmed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        FakeClock().install(monkeypatch, "runner._backend")

        class _Transport(_SlowToDieTransport):
            stops = 0

            async def confirm_stopped(self, job_id: str, workdir: str) -> None:
                self.stops += 1

        transport = _Transport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        backend = ShellBackend(transport, _config())

        await backend.cancel(JOB_ID, WORKDIR)

        assert (JOB_ID, True) in transport.terminated
        assert transport.stops == 1

    @pytest.mark.parametrize("verb", ["cancel", "delete"])
    async def test_an_unconfirmed_stop_keeps_the_control_dir(self, verb: str) -> None:
        transport = _StubbornStop()
        transport.mark_running(WORKDIR, JOB_ID)
        backend = ShellBackend(transport, _config())

        with pytest.raises(TransportError):
            await getattr(backend, verb)(JOB_ID, WORKDIR)

        assert _marker() in transport.files
        assert _cancelled_path() not in transport.files

    async def test_an_unreadable_status_does_not_block_a_cancel(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        transport = _UnreadableExit()
        transport.mark_running(WORKDIR, JOB_ID)
        backend = ShellBackend(transport, _config())

        with caplog.at_level(logging.WARNING, logger="runner._backend"):
            result = await backend.cancel(JOB_ID, WORKDIR)

        assert result.state == "exited"
        assert not transport.alive_jobs
        assert any(record.exc_info for record in caplog.records)

    async def test_a_failed_marker_write_does_not_fail_the_cancel(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        transport = _UnwritableCancelled()
        transport.mark_running(WORKDIR, JOB_ID)
        backend = ShellBackend(transport, _config())

        with caplog.at_level(logging.WARNING, logger="runner._backend"):
            result = await backend.cancel(JOB_ID, WORKDIR)

        # The heartbeat is still fresh, so only the confirmed stop says `exited`.
        assert result.state == "exited"
        assert any(JOB_ID in record.getMessage() for record in caplog.records)


class TestCreateRaces:
    @pytest.mark.parametrize("hangs_on", [_HangsOnMarkerTransport, _HangsOnSpawn])
    async def test_a_cancel_during_a_create_leaves_no_job(
        self, hangs_on: type[FakeTransport]
    ) -> None:
        transport = hangs_on()
        backend = ShellBackend(transport, _config())
        create = asyncio.create_task(
            backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))
        )
        await transport.reached.wait()

        # The create's own cleanup stops what it spawned, so nothing is left.
        with pytest.raises(JobNotFoundError):
            await backend.cancel(JOB_ID, WORKDIR)

        with pytest.raises(LaunchError, match="cancelled"):
            await create
        assert not transport.alive_jobs
        assert _control_files(transport) == []

    async def test_a_status_during_an_abandoned_launch_finds_no_job(self) -> None:
        transport = _HangsOnSpawn()
        backend = ShellBackend(transport, _config())
        create = asyncio.create_task(
            backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))
        )
        await transport.reached.wait()
        assert _marker() in transport.files

        status = asyncio.create_task(backend.status(JOB_ID, WORKDIR))
        await let_run()
        assert not status.done()
        create.cancel()

        with pytest.raises(JobNotFoundError):
            await status

    async def test_a_launch_ending_during_a_status_read_reports_its_job(self) -> None:
        transport = _SpawnsDuringStatus()
        backend = ShellBackend(transport, _config())
        create = asyncio.create_task(
            backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))
        )
        await transport.reached.wait()

        status = await backend.status(JOB_ID, WORKDIR)

        assert create.done()
        assert status.state == "running"

    async def test_two_creates_for_one_id_spawn_once(self) -> None:
        class _SlowEnvs:
            async def ensure_env(self, workdir: str) -> EnvRef:
                await asyncio.sleep(0)
                return EnvRef(hash="h", manifest_path="/store/h/pixi.toml")

        transport = FakeTransport(live_on_spawn=True)
        backend = ShellBackend(transport, _config(), _SlowEnvs())
        spec = JobCreate(workdir_path=WORKDIR)

        results = await asyncio.gather(
            backend.create(JOB_ID, spec), backend.create(JOB_ID, spec)
        )

        assert len(transport.spawned) == 1
        assert sorted(created for _, created in results) == [False, True]

    async def test_a_failed_spawn_is_confirmed_before_its_control_dir_goes(
        self,
    ) -> None:
        transport = _SpawnFails()
        backend = ShellBackend(transport, _config())

        with pytest.raises(LaunchError, match="spawn boom"):
            await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        assert transport.stops == [(JOB_ID, True)]
        assert _control_files(transport) == []

    async def test_an_unconfirmed_failed_spawn_keeps_the_launch_error(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        transport = _SpawnFails(stop_fails=True)
        backend = ShellBackend(transport, _config())

        with (
            caplog.at_level(logging.WARNING, logger="runner._backend"),
            pytest.raises(LaunchError, match="spawn boom"),
        ):
            await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        assert any(JOB_ID in record.getMessage() for record in caplog.records)
        assert _control_files(transport) == []

    async def test_a_cancel_does_not_interrupt_the_cleanup_of_a_failed_launch(
        self,
    ) -> None:
        transport = _SlowCleanup()
        backend = ShellBackend(transport, _config())
        create = asyncio.create_task(
            backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))
        )
        await transport.cleaning.wait()

        cancel = asyncio.create_task(backend.cancel(JOB_ID, WORKDIR))
        await let_run()
        assert not cancel.done()
        transport.release_cleanup.set()

        with pytest.raises(JobNotFoundError):
            await cancel
        with pytest.raises(LaunchError):
            await create
        assert _control_files(transport) == []


class TestLocalRunsDisabled:
    async def test_create_raises_when_process_transport_is_disabled(self) -> None:
        transport = FakeTransport()
        backend = ShellBackend(transport, RunnerConfig(local_runtime="disabled"))

        with pytest.raises(LocalRunsDisabledError):
            await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        assert transport.files == {}


class TestHealth:
    @pytest.mark.parametrize("runtime", ["unsafe-process", "disabled"])
    async def test_reports_transport_and_runtime(self, runtime: str) -> None:
        backend = ShellBackend(FakeTransport(), RunnerConfig(local_runtime=runtime))

        result = await backend.health()

        assert result.status == "ok"
        assert result.transport is True
        assert result.runtime == runtime
        assert result.detail is None
        assert result.image_digest is None
        assert result.kvm_available is None
        assert result.vm_cpus is None
        assert result.vm_memory_mib is None
        assert result.max_vms is None
        assert result.host_memory_mib is None

    async def test_probe_detail_degrades_health_and_is_reported(self) -> None:
        transport = FakeTransport()
        transport.probe_detail = "KVM is not available on this host"
        backend = ShellBackend(transport, RunnerConfig(local_runtime="unsafe-process"))

        result = await backend.health()

        assert result.status == "degraded"
        assert result.transport is False
        assert result.detail == "KVM is not available on this host"

    async def test_reports_all_six_fields_from_vm_health(self) -> None:
        transport = FakeTransport()
        transport.health_report = make_vm_health()
        backend = ShellBackend(transport, RunnerConfig(local_runtime="microvm"))

        result = await backend.health()

        assert result.image_digest == "sha256:x"
        assert result.kvm_available is True
        assert result.vm_cpus == 4
        assert result.vm_memory_mib == 8192
        assert result.max_vms == 2
        assert result.host_memory_mib == 65536


class TestStartAndStop:
    async def test_delegate_to_the_transport(self) -> None:
        calls: list[str] = []

        class _TrackingTransport(FakeTransport):
            async def start(self) -> None:
                calls.append("start")

            async def stop(self) -> None:
                calls.append("stop")

        backend = ShellBackend(_TrackingTransport(), _config())

        await backend.start()
        await backend.stop()

        assert calls == ["start", "stop"]


class _MirrorTransport(FakeTransport):
    """A transport whose target sees `/work` as `/mirror`."""

    async def target_path(self, path: str) -> str:
        return path.replace("/work", "/mirror", 1)


class TestTargetPath:
    async def test_the_default_leaves_the_wrapper_paths_alone(self) -> None:
        transport = FakeTransport()
        backend = ShellBackend(
            transport, _config(pixi_path="/opt/pixi", site_tier="/work/cache")
        )

        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        script = transport.files[_marker()].decode()
        assert f"CTL={control.control_dir(WORKDIR, JOB_ID)}\n" in script
        assert "/opt/pixi" in script
        assert "/mirror" not in script

    async def test_a_mirroring_transport_rewrites_ctl_pixi_and_cache(self) -> None:
        transport = _MirrorTransport()
        backend = ShellBackend(
            transport, _config(pixi_path="/work/pixi", site_tier="/work/cache")
        )

        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        script = transport.files[_marker()].decode()
        mirrored_ctl = str(control.control_dir(WORKDIR, JOB_ID)).replace(
            "/work", "/mirror", 1
        )
        assert f"CTL={mirrored_ctl}\n" in script
        assert "/mirror/pixi " in script
        assert "/mirror/cache" in script
        assert "/work/" not in script
        # The file verbs still get hub paths.
        assert not any(key.startswith("/mirror") for key in transport.files)


@pytest.mark.parametrize(
    "config",
    [
        RunnerConfig(local_runtime="slurm"),
        RunnerConfig(local_runtime="microvm", pixi=PixiLayout.from_root("/p")),
    ],
    ids=["slurm", "microvm"],
)
def test_build_backend_refuses_a_runtime_needing_a_caller_built_transport(
    config: RunnerConfig,
) -> None:
    with pytest.raises(LaunchError, match="caller-built transport"):
        build_backend(config)
