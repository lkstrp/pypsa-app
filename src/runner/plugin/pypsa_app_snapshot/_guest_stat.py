"""Decode guest-written pseudo-symlinks.

These are regular files carrying the `user.msb.override_stat` xattr.
"""

from __future__ import annotations

import errno
import os
import stat
import struct
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ._nofollow import open_regular

if TYPE_CHECKING:
    from pathlib import Path

GUEST_STAT_XATTR = "user.msb.override_stat"

_STRUCT = struct.Struct("<5I")
_VERSION = 1
# What getxattr raises for a path that carries no xattr or cannot carry one.
_NO_XATTR = frozenset({errno.ENODATA, errno.ENOTSUP, errno.ENOENT})
# A pseudo-symlink is a file holding its target, so it is never larger than this.
MAX_TARGET_BYTES = 4096


@dataclass(frozen=True)
class GuestStat:
    """The guest-supplied ownership and mode for one path."""

    uid: int
    gid: int
    mode: int


def _decode_guest_stat(raw: bytes) -> GuestStat | None:
    """Decode a raw xattr payload, `None` for any shape this version doesn't know."""
    if len(raw) != _STRUCT.size:
        return None
    version, uid, gid, mode, _reserved = _STRUCT.unpack(raw)
    if version != _VERSION:
        return None
    return GuestStat(uid=uid, gid=gid, mode=mode)


def read_guest_stat_strict(path: Path | int) -> GuestStat | None:
    """Return the guest-supplied stat recorded on `path`, or on an open file's fd.

    The result is `None` when it carries none, is gone, or off Linux. Any other
    `OSError` propagates.
    """
    if sys.platform != "linux":
        return None
    try:
        raw = os.getxattr(path, GUEST_STAT_XATTR, follow_symlinks=isinstance(path, int))
    except OSError as exc:
        if exc.errno in _NO_XATTR:
            return None
        raise
    return _decode_guest_stat(raw)


def read_guest_stat(path: Path) -> GuestStat | None:
    """Return the guest-supplied stat recorded on `path`.

    The result is `None` when it carries none, cannot be read, or off Linux.
    """
    try:
        return read_guest_stat_strict(path)
    except OSError:
        return None


def decode_symlink_target(raw: bytes) -> str | None:
    """Decode a pseudo-symlink's file content to its target.

    The result is `None` for text with a NUL.
    """
    text = raw[:MAX_TARGET_BYTES].decode("utf-8", errors="replace").strip()
    return None if "\x00" in text else text


def guest_symlink_target(path: Path) -> str | None:
    """Return the pseudo-symlink target recorded at `path`.

    The result is `None` when it is not one or cannot decode.
    """
    try:
        leaf_stat = path.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(leaf_stat.st_mode):
        return None
    guest_stat = read_guest_stat(path)
    if guest_stat is None or not stat.S_ISLNK(guest_stat.mode):
        return None
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    return decode_symlink_target(raw)


def raw_link_target(
    path: str | Path,
    leaf_stat: os.stat_result | None = None,
    *,
    dir_fd: int | None = None,
) -> str | None:
    """Return the target text of a symlink or microvm-guest pseudo-symlink at `path`.

    The result is `None` for anything else, including a path that vanished. `path`
    is relative to the folder `dir_fd` when given.

    `leaf_stat` is the caller's `lstat` of `path`, taken here when not given. Only a
    file small enough to hold a target is checked for the guest-stat xattr. Any
    other `OSError`, such as an unreadable link, xattr or pseudo-link body,
    propagates.
    """
    if leaf_stat is None:
        try:
            leaf_stat = os.stat(path, dir_fd=dir_fd, follow_symlinks=False)
        except FileNotFoundError:
            return None
    if stat.S_ISLNK(leaf_stat.st_mode):
        return os.readlink(path, dir_fd=dir_fd)
    if not stat.S_ISREG(leaf_stat.st_mode) or leaf_stat.st_size > MAX_TARGET_BYTES:
        return None
    try:
        with open_regular(path, dir_fd=dir_fd) as file:
            guest_stat = read_guest_stat_strict(file.fileno())
            if guest_stat is None or not stat.S_ISLNK(guest_stat.mode):
                return None
            return decode_symlink_target(file.read(MAX_TARGET_BYTES))
    except FileNotFoundError:
        return None
