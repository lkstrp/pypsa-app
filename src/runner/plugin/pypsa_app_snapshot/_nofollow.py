"""Reach a file below a root without following a symlink on the way.

A workdir is written by code the host does not trust, which may swap any folder
or file for a link to a host path between a check and the use.
"""

from __future__ import annotations

import contextlib
import errno
import os
import stat
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, BinaryIO

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

# What opening a path raises when it is gone or a folder of it is no folder.
NOT_THERE = frozenset({errno.ENOENT, errno.ENOTDIR, errno.ELOOP})
# What opening a socket raises, on Linux and on macOS.
_UNOPENABLE = frozenset({errno.ENXIO, errno.EOPNOTSUPP})
# A folder that is only walked through needs no read permission, by O_PATH on Linux
# and O_SEARCH on macOS.
_WALK_ONLY = getattr(os, "O_PATH", getattr(os, "O_SEARCH", 0))
_WALK_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | _WALK_ONLY


class NotRegularError(FileNotFoundError):
    """What is at the path is no regular file."""


@contextlib.contextmanager
def open_parent(
    root: Path, path: str, *, create: bool = False
) -> Generator[tuple[int, str]]:
    """Yield the fd of the folder holding `root/path`, and the name in it.

    `create` makes the missing folders. Raises `OSError` with an errno in
    `NOT_THERE` when a folder is missing, a file or a symlink.
    """
    *folders, name = PurePosixPath(path).parts
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for folder in folders:
            if create:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(folder, dir_fd=fd)
            child = os.open(
                folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd
            )
            os.close(fd)
            fd = child
        yield fd, name
    finally:
        os.close(fd)


def _open_file(path: str | Path, dir_fd: int | None = None) -> int:
    """Return a read descriptor of the regular file at `path`, through no link."""
    # Without O_NONBLOCK, opening a FIFO waits for its writer.
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(path, flags, dir_fd=dir_fd)
    except OSError as exc:
        if exc.errno in _UNOPENABLE:
            raise NotRegularError(errno.ENOENT, "no regular file") from exc
        raise
    try:
        regular = stat.S_ISREG(os.fstat(fd).st_mode)
    except BaseException:
        os.close(fd)
        raise
    if not regular:
        os.close(fd)
        raise NotRegularError(errno.ENOENT, "no regular file")
    return fd


def open_resolved(path: Path) -> int:
    """Return a read descriptor of the regular file at the resolved `path`.

    `path` is absolute and already resolved, so a link in any part of it was
    swapped in since. The caller closes the descriptor. Raises `OSError` with an
    errno in `NOT_THERE` when it is gone, a link or anything else that is no
    regular file.
    """
    root, *parts = path.parts
    *folders, name = parts or ["."]
    fd = os.open(root, _WALK_FLAGS)
    try:
        for folder in folders:
            child = os.open(folder, _WALK_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        return _open_file(name, fd)
    finally:
        os.close(fd)


@contextlib.contextmanager
def open_regular(path: str | Path, *, dir_fd: int | None = None) -> Generator[BinaryIO]:
    """Yield the regular file at `path`, relative to the folder `dir_fd`.

    Raises `OSError` with an errno in `NOT_THERE` when it is gone, a symlink or
    anything else that is no regular file.
    """
    fd = _open_file(path, dir_fd)
    try:
        with os.fdopen(fd, "rb", closefd=False) as file:
            yield file
    finally:
        os.close(fd)
