"""The one bounded read of a file a guest may have written."""

from __future__ import annotations

import errno
import os
import stat
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["RefusedFileError", "read_capped", "read_capped_with_mode"]

_CHUNK = 1024 * 1024
_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


class RefusedFileError(ValueError):
    """The path is not a regular file, or the file is larger than the limit."""


def read_capped(path: Path, limit: int) -> bytes:
    """Return the bytes of the regular file `path`, at most `limit` of them.

    Raises `RefusedFileError` for a symlink, for anything but a regular file and
    for a larger file, and `OSError` for every other failure.
    """
    return read_capped_with_mode(path, limit)[0]


def read_capped_with_mode(path: Path, limit: int) -> tuple[bytes, int]:
    """`read_capped`, plus the file's mode from the same descriptor."""
    not_regular = f"{path.name} is not a regular file"
    too_large = f"{path.name} is larger than {limit} bytes"
    try:
        fd = os.open(path, _FLAGS)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            msg = f"{path.name} is a symlink"
            raise RefusedFileError(msg) from exc
        # What opening a socket raises, on Linux and on macOS.
        if exc.errno in (errno.ENXIO, errno.EOPNOTSUPP):
            raise RefusedFileError(not_regular) from exc
        raise
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise RefusedFileError(not_regular)
        if info.st_size > limit:
            raise RefusedFileError(too_large)
        # In chunks, since one read allocates all it asks for.
        chunks: list[bytes] = []
        left = limit + 1
        while left and (chunk := os.read(fd, min(left, _CHUNK))):
            chunks.append(chunk)
            left -= len(chunk)
        if not left:
            raise RefusedFileError(too_large)
        return b"".join(chunks), stat.S_IMODE(info.st_mode)
    finally:
        os.close(fd)
