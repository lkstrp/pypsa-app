"""`ProcessTransport` cases a fake cannot mirror: real processes, modes and pid files.

The file operations it shares with `FakeTransport` run over both in
`tests/testkit/test_fake_transport.py`.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import stat
import subprocess
import time
from pathlib import Path

import pytest

from runner import _control as control
from runner._errors import TransportError
from runner._transports.local_files import LocalFiles
from runner._transports.process import ProcessTransport
from tests.runner.helpers import write_executable
from tests.support.procs import group_alive
from tests.support.waiting import async_wait_for

JOB_ID = "job-1"


@pytest.fixture
def transport() -> ProcessTransport:
    return ProcessTransport(10.0)


class TestRun:
    async def test_captures_stdout_stderr_and_nonzero_exit(self, transport):
        result = await transport.run("echo hello; echo oops 1>&2; exit 3")
        assert result.stdout == "hello\n"
        assert result.stderr == "oops\n"
        assert result.exit_status == 3

    async def test_timeout_raises_transport_error(self, transport):
        with pytest.raises(TransportError):
            await transport.run("sleep 5", timeout=0.1)


class TestUsage:
    async def test_reports_nothing(self, transport):
        assert await transport.usage(JOB_ID, "/work") == []


class TestWriteFile:
    @pytest.mark.parametrize(
        "kwargs", [{"executable": True}, {}], ids=["executable", "default"]
    )
    async def test_creates_parents_and_sets_the_executable_bit(
        self, transport, tmp_path, kwargs
    ):
        path = tmp_path / "nested" / "dir" / "script.sh"
        await transport.write_file(str(path), "#!/bin/bash\necho hi\n", **kwargs)
        assert path.read_text() == "#!/bin/bash\necho hi\n"
        assert bool(path.stat().st_mode & stat.S_IXUSR) is bool(kwargs)


class TestSpawnDetachedIsAliveAndTerminate:
    async def test_spawn_returns_immediately_and_pid_file_appears(
        self, transport, tmp_path
    ):
        workdir = tmp_path / "work"
        workdir.mkdir()
        pid_path = Path(control.control_dir(str(workdir), JOB_ID)) / control.PID_FILE
        pid_path.parent.mkdir(parents=True)
        script = write_executable(
            tmp_path, "run.sh", f'#!/bin/bash\necho $$ > "{pid_path}"\nsleep 30\n'
        )

        start = time.monotonic()
        await transport.spawn_detached(str(script), job_id=JOB_ID, workdir=str(workdir))
        elapsed = time.monotonic() - start
        assert elapsed < 2

        await async_wait_for(
            lambda: (pid_path.exists() and pid_path.read_text().strip()) or None,
            timeout=15.0,
            message="pid file never appeared",
        )

        assert await transport.is_alive(JOB_ID, str(workdir)) is True
        assert await transport.terminate(JOB_ID, str(workdir), force=True) is True

        async def gone() -> bool | None:
            return (not await transport.is_alive(JOB_ID, str(workdir))) or None

        await async_wait_for(gone, timeout=15.0, message="process never died")
        assert await transport.is_alive(JOB_ID, str(workdir)) is False

    async def test_terminate_is_false_when_pid_file_is_missing(
        self, transport, tmp_path
    ):
        workdir = tmp_path / "work"
        workdir.mkdir()

        assert await transport.terminate(JOB_ID, str(workdir)) is False
        assert await transport.is_alive(JOB_ID, str(workdir)) is False


class TestIsAliveWithoutPidFile:
    @staticmethod
    def _run_script(tmp_path: Path) -> Path:
        workdir = tmp_path / "work"
        script = control.control_file(str(workdir), JOB_ID, control.RUN_SCRIPT)
        Path(script).parent.mkdir(parents=True)
        Path(script).write_text("#!/bin/bash\n")
        return Path(script)

    @pytest.mark.parametrize(
        ("age", "alive"),
        [(0, True), (60, False), (None, False)],
        ids=["fresh", "older-than-launch-timeout", "missing"],
    )
    async def test_run_script_age_decides_liveness(self, tmp_path, age, alive):
        transport = ProcessTransport(launch_timeout=10.0)
        if age is not None:
            script = self._run_script(tmp_path)
            past = time.time() - age
            os.utime(script, (past, past))

        assert await transport.is_alive(JOB_ID, str(tmp_path / "work")) is alive

    async def test_dead_pid_reads_as_dead(self, transport, tmp_path):
        script = self._run_script(tmp_path)
        pid_path = script.parent / control.PID_FILE
        proc = await asyncio.create_subprocess_exec("true")
        await proc.wait()
        pid_path.write_text(str(proc.pid))

        assert await transport.is_alive(JOB_ID, str(tmp_path / "work")) is False


async def _spawn_run(
    transport, workdir: Path, **kwargs
) -> tuple[Path, Path, subprocess.Popen]:
    """Launch a run from its control path, as the backend does."""
    script = Path(control.control_file(str(workdir), JOB_ID, control.RUN_SCRIPT))
    script.parent.mkdir(parents=True)
    pid_path = script.parent / control.PID_FILE
    write_executable(
        script.parent,
        control.RUN_SCRIPT,
        f'#!/bin/bash\necho $$ > "{pid_path}"\nsleep 30\n',
    )
    await transport.spawn_detached(
        str(script), job_id=JOB_ID, workdir=str(workdir), **kwargs
    )
    await async_wait_for(
        lambda: (pid_path.exists() and pid_path.read_text().strip()) or None,
        timeout=15.0,
        message="pid file never appeared",
    )
    (proc,) = transport._spawned.values()
    return script, pid_path, proc


class TestFoundWithoutControlFiles:
    @pytest.mark.parametrize(
        "kwargs", [{}, {"max_duration": 60}], ids=["plain", "supervised"]
    )
    async def test_run_without_run_sh_and_pid_is_held_and_terminated(
        self, tmp_path, kwargs
    ):
        # No locale in the run env, and a workdir a C locale cannot print.
        transport = ProcessTransport(10.0, env={"PATH": os.environ["PATH"]})
        workdir = tmp_path / "Mü ller"
        workdir.mkdir()
        script, pid_path, proc = await _spawn_run(transport, workdir, **kwargs)
        try:
            script.unlink()
            pid_path.unlink()
            # A fresh transport has no handle on the process, only `ps` finds it.
            transport = ProcessTransport(10.0, env={"PATH": os.environ["PATH"]})

            assert await transport.holds(JOB_ID, str(workdir)) is True
            assert await transport.is_alive(JOB_ID, str(workdir)) is True
            assert await transport.terminate(JOB_ID, str(workdir), force=True) is True
            proc.wait(timeout=5)

            async def gone() -> bool | None:
                return (not await transport.holds(JOB_ID, str(workdir))) or None

            await async_wait_for(gone, timeout=15.0, message="run still held")
            assert await transport.is_alive(JOB_ID, str(workdir)) is False
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)

    async def test_a_supervisors_delayed_kill_does_not_hold_a_stopped_run(
        self, transport, tmp_path
    ):
        workdir = str(tmp_path / "work")
        _, _, proc = await _spawn_run(transport, tmp_path / "work", max_duration=60)
        try:
            await transport.terminate(JOB_ID, workdir)
            proc.wait(timeout=5)

            await transport.confirm_stopped(JOB_ID, workdir)

            # The delayed KILL itself is still due.
            assert group_alive(proc.pid)
        finally:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGKILL)

    async def test_the_found_group_wins_over_a_forged_pid_file(
        self, transport, tmp_path
    ):
        bystander = subprocess.Popen(  # noqa: ASYNC220 returns at once
            ["sleep", "30"], start_new_session=True
        )
        _, pid_path, proc = await _spawn_run(transport, tmp_path / "work")
        try:
            pid_path.write_text(str(bystander.pid))
            # A fresh transport has no handle on the process, only `ps` finds it.
            transport = ProcessTransport(10.0)

            assert (
                await transport.terminate(JOB_ID, str(tmp_path / "work"), force=True)
                is True
            )

            assert proc.wait(timeout=5) == -signal.SIGKILL
            assert bystander.poll() is None
        finally:
            for started in (bystander, proc):
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(started.pid, signal.SIGKILL)
                started.wait(timeout=5)

    async def test_many_runs_share_one_process_listing(
        self, transport, tmp_path, monkeypatch
    ):
        commands = []
        run = transport.run

        async def recording(cmd, **kwargs):
            commands.append(cmd)
            return await run(cmd, **kwargs)

        monkeypatch.setattr(transport, "run", recording)
        _, _, proc = await _spawn_run(transport, tmp_path / "work")
        try:
            held = await transport.held(
                ["done-1", JOB_ID, "done-2"], str(tmp_path / "work")
            )
        finally:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=5)

        assert held == {JOB_ID}
        assert len(commands) == 1

    async def test_a_process_merely_naming_the_run_script_is_not_held(
        self, transport, tmp_path
    ):
        script = control.control_file(str(tmp_path), JOB_ID, control.RUN_SCRIPT)
        bystander = subprocess.Popen(  # noqa: ASYNC220 returns at once
            ["bash", "-c", "sleep 30; :", "bash", str(script)], start_new_session=True
        )
        try:
            assert await transport.holds(JOB_ID, str(tmp_path)) is False
        finally:
            os.killpg(bystander.pid, signal.SIGKILL)
            bystander.wait(timeout=5)

    @pytest.mark.parametrize("method", ["holds", "is_alive", "terminate"])
    async def test_a_failed_process_listing_raises(self, tmp_path, method):
        shims = tmp_path / "shims"
        shims.mkdir()
        write_executable(shims, "ps", "#!/bin/sh\nexit 1\n")
        transport = ProcessTransport(
            10.0, env={"PATH": f"{shims}:{os.environ['PATH']}"}
        )

        with pytest.raises(TransportError):
            await getattr(transport, method)(JOB_ID, str(tmp_path))


class TestReadPid:
    @pytest.mark.parametrize(
        "content",
        ["0", "-1", "1", "abc", "", "12 34", "9" * 40],
        ids=["zero", "negative", "init", "word", "empty", "two", "huge"],
    )
    async def test_anything_but_a_pid_above_one_is_none(
        self, transport, tmp_path, content
    ):
        path = Path(control.control_file(str(tmp_path), JOB_ID, control.PID_FILE))
        path.parent.mkdir(parents=True)
        path.write_text(content)

        assert await transport.read_pid(JOB_ID, str(tmp_path)) is None

    async def test_reads_the_pid(self, transport, tmp_path):
        path = Path(control.control_file(str(tmp_path), JOB_ID, control.PID_FILE))
        path.parent.mkdir(parents=True)
        path.write_text("4242\n")

        assert await transport.read_pid(JOB_ID, str(tmp_path)) == 4242


class TestNonRegularControlFiles:
    @pytest.mark.parametrize("kind", ["directory", "fifo", "symlink", "missing"])
    async def test_reads_as_missing(self, transport, tmp_path, kind):
        path = tmp_path / "exitcode"
        if kind == "directory":
            path.mkdir()
        elif kind == "fifo":
            os.mkfifo(path)
        elif kind == "symlink":
            (tmp_path / "target").write_text("0")
            path.symlink_to(tmp_path / "target")

        try:
            data = await asyncio.wait_for(transport.read_range(str(path), 0, 10), 2)
        finally:
            if kind == "fifo":
                # Frees a reader stuck in `open`, which would hang the loop's exit.
                with contextlib.suppress(OSError):
                    os.close(os.open(path, os.O_WRONLY | os.O_NONBLOCK))

        assert data == b""
        assert await transport.file_size(str(path)) is None
        assert await transport.age(str(path)) is None

    @pytest.mark.skipif(os.geteuid() == 0, reason="root ignores permissions")
    async def test_a_locked_control_dir_reads_as_missing(self, transport, tmp_path):
        folder = tmp_path / "run"
        folder.mkdir()
        (folder / "exitcode").write_text("0")
        folder.chmod(0)
        try:
            path = str(folder / "exitcode")
            assert await transport.read_range(path, 0, 10) == b""
            assert await transport.file_size(path) is None
            assert await transport.age(path) is None
        finally:
            folder.chmod(0o755)


class TestProbe:
    async def test_local_execution_is_healthy(self, transport):
        assert await transport.probe() is None


def test_is_a_local_files_subclass_defining_none_of_its_names() -> None:
    assert issubclass(ProcessTransport, LocalFiles)
    shared = set(vars(ProcessTransport)) & set(vars(LocalFiles))
    assert {n for n in shared if not n.startswith(("__", "_abc"))} == set()


def _group_gone(t: ProcessTransport, pgid: int) -> bool | None:
    # Reap the supervisor, a zombie member makes macOS killpg answer EPERM.
    for proc in list(t._spawned.values()):
        proc.poll()
    return True if not group_alive(pgid) else None


async def _spawn(transport, tmp_path, body: str, **kwargs) -> tuple[Path, str]:
    workdir = tmp_path / "work"
    workdir.mkdir(exist_ok=True)
    pid_path = Path(control.control_dir(str(workdir), JOB_ID)) / control.PID_FILE
    pid_path.parent.mkdir(parents=True, exist_ok=True)
    script = write_executable(
        tmp_path, "run.sh", f'#!/bin/bash\necho $$ > "{pid_path}"\n{body}\n'
    )
    await transport.spawn_detached(
        str(script), job_id=JOB_ID, workdir=str(workdir), **kwargs
    )
    await async_wait_for(
        lambda: (pid_path.exists() and pid_path.read_text().strip()) or None,
        timeout=15.0,
        message="pid file never appeared",
    )
    return pid_path, str(workdir)


class TestEnv:
    async def test_run_honours_env(self):
        t = ProcessTransport(10.0, env={"ONLY_VAR": "x"})
        result = await t.run('echo "${ONLY_VAR}:${HOME-unset}"')
        assert result.stdout.strip() == "x:unset"

    async def test_spawned_run_sees_only_given_env(self, tmp_path):
        t = ProcessTransport(10.0, env={"ONLY_VAR": "x"})
        out = tmp_path / "env.out"
        await _spawn(t, tmp_path, f'echo "${{ONLY_VAR}}:${{HOME-unset}}" > "{out}"')
        text = await async_wait_for(
            lambda: (out.exists() and out.read_text()) or None,
            timeout=15.0,
            message="env output never appeared",
        )
        assert text.strip() == "x:unset"


class TestMaxDuration:
    async def test_run_is_killed_after_deadline(self, tmp_path):
        t = ProcessTransport(10.0)
        _, workdir = await _spawn(t, tmp_path, "sleep 60", max_duration=1)
        assert await t.is_alive(JOB_ID, workdir) is True

        async def dead() -> bool | None:
            return (not await t.is_alive(JOB_ID, workdir)) or None

        await async_wait_for(dead, timeout=15.0, message="run outlived max_duration")

    async def test_short_run_leaves_no_group_members(self, tmp_path):
        t = ProcessTransport(10.0)
        pid_path, _ = await _spawn(t, tmp_path, "sleep 0.2", max_duration=60)
        pgid = os.getpgid(int(pid_path.read_text()))
        await async_wait_for(
            lambda: _group_gone(t, pgid), timeout=15.0, message="group lingered"
        )

    async def test_term_trapping_run_is_killed_after_grace(self, tmp_path):
        t = ProcessTransport(10.0, duration_grace=0.5)
        pid_path, _ = await _spawn(
            t, tmp_path, "trap '' TERM\nwhile true; do sleep 1; done", max_duration=1
        )
        pgid = os.getpgid(int(pid_path.read_text()))
        # The final KILL takes the supervisor with the run, orphaning it; under a
        # non-reaping pid 1 (CI container) it stays a zombie `is_alive` still finds.
        await async_wait_for(
            lambda: _group_gone(t, pgid), timeout=15.0, message="TERM-trapper survived"
        )

    async def test_term_ignoring_child_is_killed_after_grace(self, tmp_path):
        t = ProcessTransport(10.0, duration_grace=0.5)
        pid_path, _ = await _spawn(
            t, tmp_path, "(trap '' TERM; sleep 60) &\nsleep 60", max_duration=1
        )
        pgid = os.getpgid(int(pid_path.read_text()))
        await async_wait_for(
            lambda: _group_gone(t, pgid), timeout=15.0, message="TERM-ignorer survived"
        )

    async def test_terminate_kills_supervised_run(self, tmp_path):
        t = ProcessTransport(10.0)
        pid_path, workdir = await _spawn(t, tmp_path, "sleep 60", max_duration=60)
        pgid = os.getpgid(int(pid_path.read_text()))
        assert await t.terminate(JOB_ID, workdir, force=True) is True
        await async_wait_for(
            lambda: _group_gone(t, pgid), timeout=15.0, message="group survived"
        )

    async def test_graceful_terminate_keeps_the_run_exit_code(self, tmp_path):
        t = ProcessTransport(10.0, duration_grace=0.5)
        ready = tmp_path / "ready"
        body = f"trap 'exit 7' TERM\ntouch \"{ready}\"\nsleep 60 &\nwait"
        pid_path, workdir = await _spawn(t, tmp_path, body, max_duration=120)
        await async_wait_for(
            lambda: ready.exists() or None, timeout=15.0, message="trap not set"
        )
        pgid = os.getpgid(int(pid_path.read_text()))
        (proc,) = t._spawned.values()
        assert await t.terminate(JOB_ID, workdir) is True
        await async_wait_for(
            lambda: _group_gone(t, pgid), timeout=15.0, message="group survived"
        )
        assert proc.wait(timeout=5) == 7
