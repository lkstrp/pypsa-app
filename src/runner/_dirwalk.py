"""Walks over trees a guest can shape, through descriptors and never a symlink."""

from __future__ import annotations

import contextlib
import os
import stat
import sys
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterator
    from pathlib import Path


_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


@contextlib.contextmanager
def dir_at(root: Path, *parts: str) -> Generator[int]:
    """Open `root/<parts>` without following a symlink below `root`."""
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in parts:
            below = os.open(part, _DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = below
        yield fd
    finally:
        os.close(fd)


@dataclass
class Dir:
    """A directory on the way from the walk's top to where it is."""

    name: str
    ident: tuple[int, int]
    names: list[str]
    below: list[str]  # subdirectories still to visit
    emptied: set[str] = field(default_factory=set)
    changed: bool = False


def _is_dir(name: str, dir_fd: int) -> bool:
    try:
        st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except OSError:
        # Reported when the entry is handled.
        return False
    return stat.S_ISDIR(st.st_mode)


def unlock(name: str | Path, dir_fd: int | None) -> None:
    """Give the owner back full access to the directory or regular file `name`.

    A guest can take it away, which would keep the entry and its bytes for good.
    """
    st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    if not (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)):
        return
    wanted = stat.S_IRWXU if stat.S_ISDIR(st.st_mode) else stat.S_IRUSR | stat.S_IWUSR
    if st.st_mode & wanted == wanted:
        return
    mode = stat.S_IMODE(st.st_mode) | wanted
    if sys.platform != "linux":
        os.chmod(name, mode, dir_fd=dir_fd, follow_symlinks=False)
        return
    # Linux changes no mode without following a symlink, except through a descriptor.
    fd = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=dir_fd)
    try:
        os.chmod(f"/proc/self/fd/{fd}", mode)  # noqa: PTH101
    finally:
        os.close(fd)


def _enter(name: str, dir_fd: int | None) -> tuple[int, Dir]:
    with contextlib.suppress(OSError):
        unlock(name, dir_fd)
    fd = os.open(name, _DIR_FLAGS, dir_fd=dir_fd)
    try:
        st = os.fstat(fd)
        names = os.listdir(fd)  # noqa: PTH208 - pathlib takes no descriptor
        below = [n for n in names if _is_dir(n, fd)]
    except OSError:
        os.close(fd)
        raise
    return fd, Dir(name, (st.st_dev, st.st_ino), names, below)


def _open_same(name: str, dir_fd: int, ident: tuple[int, int]) -> int:
    """Open the directory `name`, refused unless it is still the one `ident` names."""
    fd = os.open(name, _DIR_FLAGS, dir_fd=dir_fd)
    st = os.fstat(fd)
    if (st.st_dev, st.st_ino) != ident:
        os.close(fd)
        msg = "a directory was moved while it was swept"
        raise OSError(msg)
    return fd


def _reopen(top_fd: int, stack: list[Dir]) -> int:
    """Open the deepest directory of `stack` still in place, dropping those below."""
    fd = os.dup(top_fd)
    for depth in range(1, len(stack)):
        try:
            below = _open_same(stack[depth].name, fd, stack[depth].ident)
        except OSError:
            del stack[depth:]
            break
        os.close(fd)
        fd = below
    return fd


def walk(
    top: str, onerror: Callable[[OSError], None], *, dir_fd: int | None = None
) -> Iterator[tuple[list[Dir], int]]:
    """Walk `top` bottom-up, yielding the path to each directory and its descriptor.

    `top` is relative to `dir_fd`, if given. Unlike `os.fwalk` it holds a fixed number
    of descriptors at any depth: it comes back up through `..`, and a directory moved
    meanwhile is left where it went. Each directory gets its owner access back first.
    """
    top_fd, root = _enter(top, dir_fd)
    stack = [root]
    fd = top_fd
    try:
        fd = os.dup(top_fd)
        while True:
            here = stack[-1]
            if here.below:
                try:
                    child_fd, child = _enter(here.below.pop(), fd)
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    onerror(exc)
                    continue
                os.close(fd)
                fd = child_fd
                stack.append(child)
                continue
            yield stack, fd
            if len(stack) == 1:
                return
            child = stack.pop()
            try:
                up = _open_same("..", fd, stack[-1].ident)
                if child.changed:
                    stack[-1].emptied.add(child.name)
            except OSError as exc:
                onerror(exc)
                up = _reopen(top_fd, stack)
            os.close(fd)
            fd = up
    finally:
        if fd != top_fd:
            os.close(fd)
        os.close(top_fd)
