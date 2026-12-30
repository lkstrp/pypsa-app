"""One app per data folder: the lock and the facts of the running app."""

import errno
import fcntl
import os
import signal
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from pypsa_app.backend import local_instance
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.local_instance import (
    RunningApp,
    acquire,
    publish,
    running_app,
)

APP = RunningApp(version="2026.1.0", url="http://127.0.0.1:8000/")

# Takes the lock, leaves a child behind that inherits all it can, and waits.
_HOLDER = """
import subprocess, sys, time
from pathlib import Path
from pypsa_app.backend.local_instance import acquire

lock = acquire(Path(sys.argv[1]))
child = subprocess.Popen(
    [sys.executable, "-c", "import time; time.sleep(60)"],
    close_fds=False,
    stdout=subprocess.DEVNULL,
)
print(child.pid, flush=True)
time.sleep(60)
"""


def test_one_holder_at_a_time(tmp_path: Path):
    data = tmp_path / "data"
    first = acquire(data)
    assert first is not None
    assert acquire(data) is None

    first.release()

    again = acquire(data)
    assert again is not None
    again.release()
    assert (data / "app.lock").exists()


def test_the_lock_is_free_after_a_kill_while_a_child_still_runs(tmp_path: Path):
    holder = subprocess.Popen(
        [sys.executable, "-c", _HOLDER, str(tmp_path)],
        stdout=subprocess.PIPE,
        text=True,
    )
    child = None
    try:
        child = int(holder.stdout.readline())
        assert acquire(tmp_path) is None

        holder.kill()
        holder.wait(timeout=30)

        os.kill(child, 0)
        lock = acquire(tmp_path)
        assert lock is not None
        lock.release()
    finally:
        holder.kill()
        holder.wait(timeout=30)
        holder.stdout.close()
        if child is not None:
            os.kill(child, signal.SIGKILL)


def test_a_file_system_without_flock_names_the_local_disk(tmp_path, monkeypatch):
    def refuse(*_args):
        raise OSError(errno.ENOTSUP, "Operation not supported")

    monkeypatch.setattr(fcntl, "flock", refuse)

    with pytest.raises(UnavailableError, match="local disk"):
        acquire(tmp_path)


def test_the_published_app_is_read_back_from_a_private_file(tmp_path: Path):
    publish(tmp_path, APP)

    assert running_app(tmp_path) == APP
    assert stat.S_IMODE((tmp_path / "instance.json").stat().st_mode) == 0o600
    assert [p.name for p in tmp_path.iterdir()] == ["instance.json"]


@pytest.mark.parametrize(
    "content",
    [None, b"", b"{", b"[]", b'{"version": "1"}', b'{"version": 1, "url": "x"}'],
    ids=["missing", "empty", "cut", "list", "no-url", "wrong-type"],
)
def test_no_app_without_a_whole_file(tmp_path: Path, content):
    if content is not None:
        (tmp_path / "instance.json").write_bytes(content)

    assert running_app(tmp_path) is None


def test_clear_removes_the_facts_and_the_token(tmp_path: Path):
    publish(tmp_path, APP)
    local_instance.write_token(tmp_path)

    local_instance.clear(tmp_path)

    assert running_app(tmp_path) is None
    assert local_instance.read_token(tmp_path) is None
    local_instance.clear(tmp_path)
