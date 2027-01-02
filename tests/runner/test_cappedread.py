from __future__ import annotations

import os
import socket
from pathlib import Path

import pytest

from runner.cappedread import RefusedFileError, read_capped


def test_reads_a_file_of_exactly_the_limit(tmp_path: Path):
    (tmp_path / "f").write_bytes(b"12345")
    assert read_capped(tmp_path / "f", 5) == b"12345"


def test_refuses_a_file_over_the_limit(tmp_path: Path):
    (tmp_path / "f").write_bytes(b"123456")
    with pytest.raises(RefusedFileError, match="5 bytes"):
        read_capped(tmp_path / "f", 5)


def test_refuses_a_file_that_holds_more_than_its_size_says():
    # procfs reports size 0, as a file that grows after the fstat would.
    status = Path("/proc/self/status")
    if not status.exists():
        pytest.skip("no procfs")
    with pytest.raises(RefusedFileError, match="5 bytes"):
        read_capped(status, 5)


def test_refuses_a_fifo_without_blocking(tmp_path: Path):
    os.mkfifo(tmp_path / "f")
    with pytest.raises(RefusedFileError, match="not a regular file"):
        read_capped(tmp_path / "f", 5)


def test_refuses_a_socket(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # A relative name keeps the address under the length limit of AF_UNIX.
    monkeypatch.chdir(tmp_path)
    with socket.socket(socket.AF_UNIX) as server:
        server.bind("f")
        with pytest.raises(RefusedFileError, match="not a regular file"):
            read_capped(tmp_path / "f", 5)


def test_refuses_a_directory(tmp_path: Path):
    with pytest.raises(RefusedFileError, match="not a regular file"):
        read_capped(tmp_path, 5)


def test_refuses_a_symlink_to_a_small_file(tmp_path: Path):
    (tmp_path / "target").write_bytes(b"x")
    (tmp_path / "f").symlink_to(tmp_path / "target")
    with pytest.raises(RefusedFileError, match="symlink"):
        read_capped(tmp_path / "f", 5)


def test_a_missing_file_stays_an_os_error(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        read_capped(tmp_path / "f", 5)
