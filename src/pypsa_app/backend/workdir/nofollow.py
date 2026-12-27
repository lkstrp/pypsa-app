"""Reach a file below a root without following a symlink on the way.

A workdir is written by code the host does not trust, which may swap any folder
or file for a link to a host path between a check and the use.
"""

from __future__ import annotations

import contextlib
import errno
import os
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

# What opening a path raises when it is gone or a folder of it is no folder.
NOT_THERE = frozenset({errno.ENOENT, errno.ENOTDIR, errno.ELOOP})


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
