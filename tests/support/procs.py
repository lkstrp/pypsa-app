"""Liveness checks for killed processes, fresh interpreters and real local apps.

Zombies count as dead.

An orphan reparents to pid 1, and in a container whose pid 1 does not reap
(a CI job container), a killed orphan stays a zombie, which `os.kill(pid, 0)`
still finds. On Linux `/proc` tells the zombie apart; elsewhere the signal
probe is all there is, and an init that reaps keeps it truthful.
"""

from __future__ import annotations

import contextlib
import os
import shlex
import signal
import socket
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from runner import _control as control
from tests.support.waiting import wait_for

if TYPE_CHECKING:
    import uuid

_PROC = Path("/proc")


def _stat_fields(stat_path: Path) -> list[str] | None:
    """State, ppid, pgrp, ... of `/proc/<pid>/stat`, past the `(comm)` field."""
    try:
        text = stat_path.read_text()
    except OSError:
        return None
    return text[text.rindex(")") + 2 :].split()


def pid_alive(pid: int) -> bool:
    """True while `pid` exists and is not a zombie."""
    if not _PROC.is_dir():
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True
    fields = _stat_fields(_PROC / str(pid) / "stat")
    return fields is not None and fields[0] != "Z"


def group_alive(pgid: int) -> bool:
    """True while any non-zombie process is in process group `pgid`."""
    if not _PROC.is_dir():
        try:
            os.killpg(pgid, 0)
        except (ProcessLookupError, PermissionError):
            # macOS answers EPERM while the group is only dying zombies.
            return False
        return True
    for stat_path in _PROC.glob("[0-9]*/stat"):
        fields = _stat_fields(stat_path)
        if fields is not None and fields[0] != "Z" and int(fields[2]) == pgid:
            return True
    return False


def run_without(
    modules: tuple[str, ...], code: str, tmp_path: Path, env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    """Run `code` in a fresh process in which `modules` cannot be imported."""
    inherited = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("PYPSA_APP_", "KATALOG_"))
    }
    block = f"import sys\nsys.modules.update(dict.fromkeys({modules!r}))\n"
    return subprocess.run(
        [sys.executable, "-c", block + code],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
        cwd=tmp_path,
        env=inherited | {"PYPSA_APP_APP_DATA_DIR": str(tmp_path / "data")} | env,
    )


def app_port() -> int:
    """A free port, or `PYTEST_APP_PORT` where only one port can be reached.

    With it, tests that start an app run one at a time.
    """
    if fixed := os.environ.get("PYTEST_APP_PORT"):
        return int(fixed)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class LocalApps:
    """`pypsa-app` processes over one data folder, all killed at the end."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.data = root / "data"
        self.port = app_port()
        self.url = f"http://127.0.0.1:{self.port}/"
        #: Every link a process handed to the browser.
        self.browser = root / "browser"
        self._started: list[tuple[subprocess.Popen[bytes], Path]] = []
        (root / "home").mkdir()

    def env(self) -> dict[str, str]:
        record = (
            shlex.join(["sh", "-c", 'echo "$1" >> "$0"', str(self.browser)]) + " %s"
        )
        return {
            **{k: v for k, v in os.environ.items() if not k.startswith("PYPSA_APP_")},
            "PYPSA_APP_APP_DATA_DIR": str(self.data),
            "HOME": str(self.root / "home"),
            "BROWSER": record,
            "PYTHONUNBUFFERED": "1",
        }

    def start(self, *args: str, cwd: Path | None = None) -> subprocess.Popen[bytes]:
        log = self.root / f"app-{len(self._started)}.log"
        with log.open("wb") as out:
            # A group of its own, so that a kill takes reload children along.
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "pypsa_app.cli",
                    "--port",
                    str(self.port),
                    *args,
                ],
                cwd=cwd or self.root,
                env=self.env(),
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        self._started.append((proc, log))
        return proc

    def output(self, proc: subprocess.Popen[bytes]) -> str:
        log = next(log for started, log in self._started if started is proc)
        return log.read_text(errors="replace")

    def finished(self, proc: subprocess.Popen[bytes], timeout: float = 120) -> int:
        try:
            return proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            raise AssertionError(self.output(proc)) from None

    def close(self) -> None:
        for proc, _ in self._started:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=30)


def wait_dead(pid: int, timeout: float = 10.0) -> None:
    """Block until `pid` is gone, else fail at ``timeout``."""
    wait_for(
        lambda: True if not pid_alive(pid) else None,
        timeout=timeout,
        interval=0.05,
        message=f"process {pid} outlived the call",
    )


def wait_for_pid(workdir: Path, run_id: uuid.UUID, timeout: float = 30.0) -> int:
    """Read the runner's own control-directory pid file for this job."""
    pid_path = Path(control.control_file(str(workdir), str(run_id), control.PID_FILE))

    def _check() -> int | None:
        if not pid_path.is_file():
            return None
        text = pid_path.read_text().strip()
        return int(text) if text else None

    return wait_for(_check, timeout=timeout, message=f"{pid_path} was never written")
