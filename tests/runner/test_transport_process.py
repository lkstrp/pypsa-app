"""`ProcessTransport` cases a fake cannot mirror: real processes, modes and pid files.

The file operations it shares with `FakeTransport` run over both in
`tests/testkit/test_fake_transport.py`.
"""

from __future__ import annotations

import asyncio
import os
import stat
import time
from pathlib import Path

import pytest

from runner import _control as control
from runner._errors import TransportError
from runner._transports.local_files import LocalFiles
from runner._transports.process import ProcessTransport
from tests.runner.helpers import write_executable
from tests.support.memory import peak_traced
from tests.support.procs import group_alive, wait_dead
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

    async def test_a_timeout_kills_the_grandchild(self, transport, tmp_path):
        pid_file = tmp_path / "pid"

        with pytest.raises(TransportError, match="timed out"):
            await transport.run(f"sleep 30 & echo $! > {pid_file}; wait", timeout=1)

        wait_dead(int(pid_file.read_text()))

    async def test_output_over_16_mib_is_an_error(self, transport):
        with peak_traced() as peak, pytest.raises(TransportError, match="more than"):
            await transport.run("exec head -c 100000000 /dev/zero")

        assert peak.bytes < 32 * 1024 * 1024


class TestReadPid:
    async def test_a_huge_pid_file_is_not_read_whole(self, transport, tmp_path):
        pid_path = Path(control.control_dir(str(tmp_path), JOB_ID)) / control.PID_FILE
        pid_path.parent.mkdir(parents=True)
        pid_path.write_bytes(b"12345" + b"\n" * 100_000_000)

        with peak_traced() as peak:
            pid = await transport.read_pid(JOB_ID, str(tmp_path))

        assert pid == 12345
        assert peak.bytes < 1024 * 1024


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
