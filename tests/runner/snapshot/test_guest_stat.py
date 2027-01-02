"""Decoding of guest-written pseudo-symlinks, skipped where the xattr cannot be
planted."""

from __future__ import annotations

import os
import struct
from typing import TYPE_CHECKING

import pytest

from runner.plugin.pypsa_app_snapshot import _guest_stat as guest_stat
from runner.plugin.pypsa_app_snapshot._guest_stat import (
    GuestStat,
    guest_symlink_target,
    raw_link_target,
    read_guest_stat,
)
from tests.support.xattr import plant_guest_stat as _plant_guest_stat
from tests.support.xattr import plant_raw_guest_stat

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

# The recorded guest value from the task spec, version=1, uid=1000, gid=1000,
# mode=0o120777 (S_IFLNK | 0o777), reserved=0.
_RECORDED_SYMLINK_VALUE = bytes.fromhex("01000000e8030000e8030000ffa1000000000000")


# --- the byte shapes read_guest_stat accepts and refuses ---------------------


def test_read_guest_stat_decodes_the_recorded_symlink_value(tmp_path: Path) -> None:
    path = tmp_path / "pseudo-link"
    path.write_text("../elsewhere")
    plant_raw_guest_stat(path, _RECORDED_SYMLINK_VALUE)

    assert read_guest_stat(path) == GuestStat(uid=1000, gid=1000, mode=0o120777)


@pytest.mark.parametrize(
    "value",
    [struct.pack("<5I", 2, 1000, 1000, 0o120777, 0), struct.pack("<3I", 1, 1000, 1000)],
    ids=["future-version", "wrong-length"],
)
def test_read_guest_stat_rejects_a_malformed_value(
    tmp_path: Path, value: bytes
) -> None:
    path = tmp_path / "pseudo-link"
    path.write_text("../elsewhere")
    plant_raw_guest_stat(path, value)

    assert read_guest_stat(path) is None


def test_guest_symlink_target_rejects_an_embedded_nul_byte(tmp_path: Path) -> None:
    """`Path(...).resolve()` raises `ValueError: embedded null character` on
    a string carrying a NUL, so a guest-controlled target text must never
    reach path resolution with one still inside it.
    """
    path = tmp_path / "pseudo-link"
    path.write_bytes(b"foo\x00bar")
    _plant_guest_stat(path, uid=1000, gid=1000, mode=0o120777)

    assert guest_symlink_target(path) is None


def test_guest_symlink_target_strips_and_decodes_plain_text(tmp_path: Path) -> None:
    path = tmp_path / "pseudo-link"
    path.write_bytes(b"results/net.nc\n")
    _plant_guest_stat(path, uid=1000, gid=1000, mode=0o120777)

    assert guest_symlink_target(path) == "results/net.nc"


# --- the readers return None for a plain file or a missing path ---------------

_READERS = [
    read_guest_stat,
    guest_symlink_target,
    pytest.param(
        guest_stat.read_guest_stat_strict,
        marks=pytest.mark.skipif(not hasattr(os, "getxattr"), reason="no os.getxattr"),
    ),
]


@pytest.mark.parametrize("read", _READERS)
def test_a_reader_is_none_without_an_xattr(
    tmp_path: Path, read: Callable[[Path], object]
) -> None:
    path = tmp_path / "plain-file"
    path.write_text("just a file")

    assert read(path) is None


@pytest.mark.parametrize("read", [read_guest_stat, guest_symlink_target])
def test_a_reader_is_none_for_a_missing_path(
    tmp_path: Path, read: Callable[[Path], object]
) -> None:
    assert read(tmp_path / "nope") is None


# --- guest_symlink_target ----------------------------------------------------


def test_guest_symlink_target_is_none_for_a_regular_mode_xattr(
    tmp_path: Path,
) -> None:
    path = tmp_path / "real-file"
    path.write_text("just data")
    _plant_guest_stat(path, uid=1000, gid=1000, mode=0o100644)

    assert guest_symlink_target(path) is None


def test_guest_symlink_target_is_none_for_a_real_symlink(tmp_path: Path) -> None:
    target = tmp_path / "target.txt"
    target.write_text("hi")
    link = tmp_path / "real-link"
    link.symlink_to(target)

    assert guest_symlink_target(link) is None


_NEEDS_GETXATTR = pytest.mark.skipif(
    not hasattr(os, "getxattr"), reason="no os.getxattr"
)


@_NEEDS_GETXATTR
def test_guest_symlink_target_is_none_for_a_file_too_large_to_hold_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "large"
    path.write_bytes(b"x" * (guest_stat.MAX_TARGET_BYTES + 1))
    monkeypatch.setattr(os, "getxattr", lambda *_a, **_k: _RECORDED_SYMLINK_VALUE)

    assert guest_symlink_target(path) is None


@_NEEDS_GETXATTR
def test_guest_symlink_target_reads_the_file_it_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "pseudo-link"
    path.write_text("results/net.nc")
    large = tmp_path / "large"
    large.write_bytes(b"x" * (1 << 20))

    def swap_then_getxattr(*_a: object, **_k: object) -> bytes:
        large.replace(path)
        return _RECORDED_SYMLINK_VALUE

    monkeypatch.setattr(os, "getxattr", swap_then_getxattr)

    assert guest_symlink_target(path) == "results/net.nc"


# --- raw_link_target ---------------------------------------------------------


def _guest_link(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    monkeypatch.setattr(
        guest_stat,
        "read_guest_stat_strict",
        lambda fd: (
            GuestStat(1000, 1000, 0o120777)
            if os.fstat(fd).st_ino == os.lstat(path).st_ino
            else None
        ),
    )


def _raise(exc: OSError) -> Callable[..., None]:
    def _fail(*_args: object, **_kwargs: object) -> None:
        raise exc

    return _fail


def test_raw_link_target_raises_on_an_unreadable_guest_stat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "pseudo-link"
    path.write_text("results/net.nc")
    monkeypatch.setattr(
        guest_stat, "read_guest_stat_strict", _raise(PermissionError("xattr"))
    )

    with pytest.raises(PermissionError):
        raw_link_target(path)


def test_raw_link_target_raises_on_an_unreadable_pseudo_link_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "pseudo-link"
    path.write_text("results/net.nc")
    _guest_link(monkeypatch, path)
    monkeypatch.setattr(os, "fdopen", _raise(PermissionError("body")))

    with pytest.raises(PermissionError):
        raw_link_target(path)


def test_raw_link_target_reads_a_guest_pseudo_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "pseudo-link"
    path.write_text("results/net.nc\n")
    _guest_link(monkeypatch, path)

    assert raw_link_target(path) == "results/net.nc"


def test_raw_link_target_uses_a_given_lstat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "pseudo-link"
    path.write_text("results/net.nc")
    leaf = os.lstat(path)
    _guest_link(monkeypatch, path)
    monkeypatch.setattr(os, "stat", _raise(AssertionError("lstat")))

    assert raw_link_target(path, leaf) == "results/net.nc"
