"""`SshSession` against the fake ssh shim, not a real cluster."""

from __future__ import annotations

import asyncio
import os
import re
import shlex
import shutil
import signal
import sys
import tempfile
import time
from pathlib import Path

import pytest

from runner._errors import ConnectionLost, TransportError
from runner._transports.ssh import SshSession, SshTarget, ssh_control_root
from tests.runner.helpers import prepend_path, write_executable
from tests.support.memory import peak_traced
from tests.support.procs import wait_dead
from tests.support.slurm_shim import write_slurm_shims
from tests.support.waiting import async_wait_for

_MUX_NAME_RE = r"m[0-9a-f]{12}"


def make_target(**overrides: object) -> SshTarget:
    defaults: dict[str, object] = {
        "name": "hpc-a",
        "host": "hpc.example.com",
        "user": "runner",
        "key_path": "/keys/hpc",
        "known_hosts": "/keys/known_hosts",
    }
    defaults.update(overrides)
    return SshTarget(**defaults)


def alias_target() -> SshTarget:
    """A target naming only its host, everything else left to ssh config."""
    return SshTarget(name="hpc-a", host="hpc.example.com")


def _failing_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str) -> None:
    write_executable(tmp_path / "one-off-shim", "ssh", script)
    prepend_path(monkeypatch, tmp_path / "one-off-shim")


@pytest.fixture
def shimmed_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    shim_dir = write_slurm_shims(tmp_path / "shims")
    prepend_path(monkeypatch, shim_dir)
    return shim_dir


@pytest.fixture
def session(shimmed_path: Path, tmp_path: Path) -> SshSession:
    return SshSession(make_target(), tmp_path / "control")


def _mux_name(session: SshSession) -> str:
    (path,) = [
        o.removeprefix("ControlPath=")
        for o in session.ssh_options()
        if o.startswith("ControlPath=")
    ]
    return Path(path).name


class TestTarget:
    @pytest.mark.parametrize(
        ("target", "login"),
        [
            (make_target(), "runner@hpc.example.com"),
            (alias_target(), "hpc.example.com"),
        ],
        ids=["user-at-host", "bare-host"],
    )
    def test_login(self, target: SshTarget, login: str) -> None:
        assert target.login == login


class TestOptions:
    def test_control_dir_created_on_construction(self, tmp_path: Path) -> None:
        control_dir = tmp_path / "control" / "nested"
        assert not control_dir.exists()

        SshSession(make_target(), control_dir)

        assert control_dir.is_dir()

    def test_alias_target_leaves_key_and_known_hosts_to_ssh(
        self, tmp_path: Path
    ) -> None:
        options = SshSession(alias_target(), tmp_path / "control").ssh_options()

        assert "-i" not in options
        assert not any(
            o.startswith(("UserKnownHostsFile=", "StrictHostKeyChecking="))
            for o in options
        )
        assert "BatchMode=yes" in options
        assert "ControlMaster=auto" in options
        assert "ControlPersist=600" in options
        assert any(o.startswith("ControlPath=") for o in options)

    def test_explicit_options_are_unchanged(self, tmp_path: Path) -> None:
        session = SshSession(make_target(), tmp_path / "control")

        assert session.ssh_options() == [
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            "UserKnownHostsFile=/keys/known_hosts",
            "-i",
            "/keys/hpc",
            "-o",
            "ControlMaster=auto",
            "-o",
            f"ControlPath={tmp_path / 'control'}/{_mux_name(session)}",
            "-o",
            "ControlPersist=600",
        ]

    def test_mux_name_is_hex_stable_and_keyed_by_name_and_login(
        self, tmp_path: Path
    ) -> None:
        def name(**overrides: object) -> str:
            return _mux_name(SshSession(make_target(**overrides), tmp_path / "control"))

        assert re.fullmatch(_MUX_NAME_RE, name())
        assert name() == name()
        assert name() != name(host="other")
        assert name() != name(name="hpc-b")
        assert name() != name(user="someone-else")

    def test_mux_socket_path_fits_macos_sun_path_budget(self) -> None:
        """The ControlPath plus ssh's 17-char bind suffix fits macOS's 103 `sun_path` characters."""
        macos_tempdir = "/var/folders/xx/" + "x" * 31 + "/T"
        assert len(macos_tempdir) == 49

        session = SshSession(make_target(), Path("/tmp/control"))
        control_path = (
            f"{macos_tempdir}/pypsa-app-ssh-{os.getuid()}/{_mux_name(session)}"
        )

        ssh_bind_suffix_len = 17
        assert len(control_path) + ssh_bind_suffix_len <= 103


class TestRun:
    async def test_returns_stdout_of_shim_executed_command(
        self, session: SshSession
    ) -> None:
        result = await session.run("echo hello-from-remote")
        assert result.stdout.strip() == "hello-from-remote"
        assert result.exit_status == 0

    @pytest.mark.parametrize(
        ("script", "message"),
        [
            (
                "#!/bin/bash\necho 'Host key verification failed.' >&2\nexit 255\n",
                r"Host key verification failed\.",
            ),
            ("#!/bin/bash\nexit 255\n", r"ssh failed \(exit 255\)"),
        ],
        ids=["stderr", "silent"],
    )
    async def test_exit_255_raises_transport_error(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        script: str,
        message: str,
    ) -> None:
        _failing_path(tmp_path, monkeypatch, script)
        session = SshSession(make_target(), tmp_path / "control")

        with pytest.raises(TransportError, match=message):
            await session.run("true")

    async def test_silent_nonzero_exit_names_the_command(
        self, session: SshSession
    ) -> None:
        with pytest.raises(TransportError, match=r"ssh failed \(exit 7\)"):
            await session.run("exit 7")

    async def test_cancellation_kills_the_child(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        pid_file = tmp_path / "child.pid"
        _failing_path(
            tmp_path,
            monkeypatch,
            f"#!/bin/bash\necho $$ > {pid_file}\nexec sleep 30\n",
        )
        session = SshSession(make_target(), tmp_path / "control")
        task = asyncio.ensure_future(session.run("true"))
        await async_wait_for(
            lambda: (pid_file.exists() and pid_file.read_text().strip()) or None,
            timeout=15.0,
            interval=0.05,
            message="child pid file never appeared",
        )
        pid = int(pid_file.read_text())

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)

    async def test_check_false_returns_nonzero_result(
        self, session: SshSession
    ) -> None:
        result = await session.run("exit 7", check=False)
        assert result.exit_status == 7

    async def test_stdin_reaches_the_remote_command(self, session: SshSession) -> None:
        result = await session.run("cat", stdin=b"piped-in")
        assert result.stdout == "piped-in"

    async def test_timeout_kills_and_raises_transport_error(
        self, session: SshSession
    ) -> None:
        with pytest.raises(TransportError):
            await session.run("sleep 5", timeout=0.2)


class TestFileSize:
    async def test_returns_byte_length(
        self, session: SshSession, tmp_path: Path
    ) -> None:
        remote_file = tmp_path / "remote.txt"
        remote_file.write_text("hello world")

        assert await session.file_size(str(remote_file)) == len(b"hello world")

    @pytest.mark.parametrize("name", ["nope.txt", ""], ids=["missing", "directory"])
    async def test_missing_or_directory_is_none(
        self, session: SshSession, tmp_path: Path, name: str
    ) -> None:
        assert await session.file_size(str(tmp_path / name)) is None

    async def test_transport_failure_raises(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _failing_path(
            tmp_path,
            monkeypatch,
            "#!/bin/bash\necho 'Host key verification failed.' >&2\nexit 255\n",
        )
        session = SshSession(make_target(), tmp_path / "control")

        with pytest.raises(TransportError, match=r"Host key verification failed\."):
            await session.file_size("/some/remote/path")

    async def test_garbled_stat_output_raises_value_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _failing_path(tmp_path, monkeypatch, "#!/bin/bash\necho 'not-a-number'\n")
        session = SshSession(make_target(), tmp_path / "control")

        with pytest.raises(ValueError, match="not-a-number"):
            await session.file_size("/some/remote/path")


class TestReadRange:
    async def test_exact_bytes_across_multibyte_boundary(
        self, session: SshSession, tmp_path: Path
    ) -> None:
        remote_file = tmp_path / "remote.bin"
        content = "hello wörld 😀 goodbye".encode()
        remote_file.write_bytes(content)
        offset = content.index("ö".encode()) + 1

        result = await session.read_range(str(remote_file), offset, 5)

        assert result == content[offset : offset + 5]

    @pytest.mark.parametrize(
        ("name", "offset"),
        [("remote.txt", 1000), ("nope.txt", 0)],
        ids=["past-end", "missing"],
    )
    async def test_past_end_or_missing_is_empty(
        self, session: SshSession, tmp_path: Path, name: str, offset: int
    ) -> None:
        (tmp_path / "remote.txt").write_text("short")

        assert await session.read_range(str(tmp_path / name), offset, 10) == b""

    async def test_transport_failure_raises(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _failing_path(
            tmp_path,
            monkeypatch,
            "#!/bin/bash\necho 'Host key verification failed.' >&2\nexit 255\n",
        )
        session = SshSession(make_target(), tmp_path / "control")

        with pytest.raises(TransportError, match=r"Host key verification failed\."):
            await session.read_range("/some/remote/path", 0, 10)


@pytest.mark.skipif(shutil.which("rsync") is None, reason="needs rsync")
async def test_rsync_copies_directory_keeping_mtimes(
    session: SshSession, tmp_path: Path
) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.txt").write_text("content-a")
    (src / "sub").mkdir()
    (src / "sub" / "b.txt").write_text("content-b")
    old_mtime = 1_600_000_000
    for f in [src / "a.txt", src / "sub" / "b.txt"]:
        os.utime(f, (old_mtime, old_mtime))
    dest = tmp_path / "dest"

    result = await session.rsync(
        ["-a", f"{src}/", f"{session.target.login}:{dest}/"], timeout=30
    )

    assert result.exit_status == 0
    assert (dest / "a.txt").read_text() == "content-a"
    assert (dest / "sub" / "b.txt").read_text() == "content-b"
    assert int((dest / "a.txt").stat().st_mtime) == old_mtime
    assert int((dest / "sub" / "b.txt").stat().st_mtime) == old_mtime


class TestControlRoot:
    def test_is_a_per_uid_directory_under_tempdir(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
        assert ssh_control_root() == tmp_path / f"pypsa-app-ssh-{os.getuid()}"

    def test_refuses_a_planted_symlink(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        (tmp_path / f"pypsa-app-ssh-{os.getuid()}").symlink_to(elsewhere)

        with pytest.raises(TransportError):
            ssh_control_root()

    def test_refuses_a_dangling_symlink(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
        (tmp_path / f"pypsa-app-ssh-{os.getuid()}").symlink_to(tmp_path / "gone")

        with pytest.raises(TransportError):
            ssh_control_root()

    def test_refuses_a_foreign_uid_directory(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
        (tmp_path / f"pypsa-app-ssh-{os.getuid()}").mkdir()
        real_lstat = os.lstat

        def foreign(path: object, *a: object, **k: object) -> os.stat_result:
            st = real_lstat(path, *a, **k)
            values = list(st)
            values[4] = st.st_uid + 1
            return os.stat_result(values)

        monkeypatch.setattr(os, "lstat", foreign)

        with pytest.raises(TransportError, match="owned by uid"):
            ssh_control_root()


class TestBoundedOutput:
    async def test_output_at_the_limit_returns(self, session: SshSession) -> None:
        result = await session.run("printf 12345678", max_output=8)

        assert result.stdout == "12345678"

    async def test_one_byte_over_the_limit_is_an_error_not_a_lost_connection(
        self, session: SshSession
    ) -> None:
        with pytest.raises(TransportError, match="more than 8 bytes") as info:
            await session.run("printf 123456789", max_output=8)

        assert not isinstance(info.value, ConnectionLost)

    async def test_100_mb_of_output_raises_in_bounded_memory_and_kills_the_command(
        self, session: SshSession, tmp_path: Path
    ) -> None:
        pid_file = tmp_path / "pid"

        with peak_traced() as peak, pytest.raises(TransportError):
            await session.run(
                f"head -c 100000000 /dev/zero; sleep 30 & echo $! > {pid_file}; wait"
            )
        assert peak.bytes < 32 * 1024 * 1024

        with pytest.raises(TransportError):
            await session.run(f"echo $$ > {pid_file}; exec yes")
        wait_dead(int(pid_file.read_text()))

    async def test_only_the_end_of_stderr_is_kept(self, session: SshSession) -> None:
        result = await session.run("head -c 10000000 /dev/zero >&2; echo END >&2")

        assert len(result.stderr) == 64 * 1024
        assert result.stderr.endswith("\0END\n")

    async def test_large_input_and_output_do_not_deadlock(
        self, session: SshSession
    ) -> None:
        text = "0123456789abcdef" * 512 * 1024

        result = await session.run("cat", stdin=text.encode(), timeout=30)

        assert result.stdout == text

    async def test_a_command_that_ignores_its_input_succeeds(
        self, session: SshSession
    ) -> None:
        result = await session.run("echo done", stdin=b"x" * 8 * 1024 * 1024)

        assert result.stdout == "done\n"

    async def test_a_timeout_kills_the_grandchild(
        self, session: SshSession, tmp_path: Path
    ) -> None:
        pid_file = tmp_path / "pid"

        with pytest.raises(ConnectionLost, match="timed out"):
            await session.run(f"sleep 30 & echo $! > {pid_file}; wait", timeout=1)

        wait_dead(int(pid_file.read_text()))

    async def test_a_cancellation_kills_the_grandchild(
        self, session: SshSession, tmp_path: Path
    ) -> None:
        pid_file = tmp_path / "pid"
        running = asyncio.create_task(
            session.run(f"sleep 30 & echo $! > {pid_file}; wait")
        )
        await async_wait_for(
            lambda: (pid_file.exists() and pid_file.read_text().strip()) or None,
            timeout=10.0,
            message="the command never started",
        )

        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running

        wait_dead(int(pid_file.read_text()))

    async def test_a_timeout_returns_though_a_detached_process_holds_the_pipes(
        self, session: SshSession, tmp_path: Path
    ) -> None:
        pid_file = tmp_path / "pid"
        detached = (
            f"import os, time; os.setsid(); "
            f"open('{pid_file}', 'w').write(str(os.getpid())); time.sleep(60)"
        )
        command = f"{shlex.quote(sys.executable)} -c {shlex.quote(detached)} & wait"
        started = time.monotonic()

        try:
            with pytest.raises(ConnectionLost):
                await session.run(command, timeout=2)
            assert time.monotonic() - started < 20
        finally:
            os.kill(int(pid_file.read_text()), signal.SIGKILL)
