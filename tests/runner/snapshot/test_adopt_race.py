"""Adopting a workdir file into the tier."""

from __future__ import annotations

import hashlib
import importlib
import io
import os
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from pathlib import Path

mat = importlib.import_module("runner.plugin.pypsa_app_snapshot._materialise")
from runner.plugin.pypsa_app_snapshot._walk import hash_file, tier_object  # noqa: E402


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")
def test_adopt_of_an_unreadable_candidate_falls_back(tmp_path: Path) -> None:
    work, tier = tmp_path / "w", tmp_path / "t"
    work.mkdir()
    src = work / "net.nc"
    src.write_bytes(b"network bytes")
    src.chmod(0)
    assert mat._adopt_file(work, "net.nc", 13, sha(b"network bytes"), tier) is False


def test_adopt_commits_only_bytes_that_match_the_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work, tier = tmp_path / "w", tmp_path / "t"
    work.mkdir()
    src = work / "net.nc"
    src.write_bytes(b"network bytes")
    digest = sha(b"network bytes")
    real = mat.hash_file

    def hash_then_edit(path: Path) -> str:
        out = real(path)
        if path == src:
            src.write_bytes(b"edited bytes!")  # same size, a concurrent writer
        return out

    monkeypatch.setattr(mat, "hash_file", hash_then_edit)
    mat._adopt_file(work, "net.nc", 13, digest, tier)
    blob = tier_object(tier, digest)
    assert not blob.exists() or hash_file(blob) == digest


def test_adopt_refuses_a_source_edited_during_the_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work, tier = tmp_path / "w", tmp_path / "t"
    work.mkdir()
    src = work / "net.nc"
    src.write_bytes(b"network bytes")
    digest = sha(b"network bytes")

    real_fdopen = os.fdopen

    def fdopen_edited(fd: int, *args: object, **kwargs: object) -> io.IOBase:
        if os.fstat(fd).st_ino == src.stat().st_ino:
            src.write_bytes(b"edited bytes!")  # a writer changed the file mid-copy
        return real_fdopen(fd, *args, **kwargs)

    monkeypatch.setattr(mat.os, "fdopen", fdopen_edited)
    assert mat._adopt_file(work, "net.nc", 13, digest, tier) is False
    assert not tier_object(tier, digest).exists()


def test_adopt_of_a_candidate_failing_mid_read_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work, tier = tmp_path / "w", tmp_path / "t"
    work.mkdir()
    src = work / "net.nc"
    src.write_bytes(b"network bytes")
    digest = sha(b"network bytes")

    class FailingRead(io.FileIO):
        def read(self, *_args: object) -> bytes:
            raise OSError(5, "Input/output error")

    real_fdopen = os.fdopen

    def fdopen_failing(fd: int, *args: object, **kwargs: object) -> io.IOBase:
        if os.fstat(fd).st_ino == src.stat().st_ino:
            return FailingRead(fd, "rb")
        return real_fdopen(fd, *args, **kwargs)

    monkeypatch.setattr(mat.os, "fdopen", fdopen_failing)
    assert mat._adopt_file(work, "net.nc", 13, digest, tier) is False
    assert not tier_object(tier, digest).exists()
