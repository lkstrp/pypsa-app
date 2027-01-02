"""Copy a folder the guest writes, through no link it may swap in meanwhile."""

from __future__ import annotations

import contextlib
import errno
import os
import shutil
import stat
from typing import TYPE_CHECKING, Literal

from pypsa_app.backend.errors import UnprocessableError
from runner.plugin.pypsa_app_snapshot import NOT_THERE, open_parent, open_regular

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from pathlib import Path

    type Ignore = Callable[[str, list[str]], list[str]]
    type Links = Literal["keep", "drop"]

# Each open level holds two descriptors, and the guest chooses the depth.
_MAX_DEPTH = 100
_FOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
# And what reading a link raises once something else took its place.
_VANISHED = NOT_THERE | {errno.EINVAL}


def copy_tree(
    src: Path,
    dst: Path,
    *,
    ignore: Ignore,
    links: Links,
    below: str = "",
) -> None:
    """Copy the folder `src/below` into `dst`, which may already exist.

    `links` "keep" recreates a link with the same target, "drop" leaves it out. FIFOs,
    sockets, devices and entries that vanished meanwhile are left out, and so is
    everything when `below` is gone or has a link on the way. `ignore` is called as
    by `shutil.copytree`. Folders nested more than `_MAX_DEPTH` deep are an
    `UnprocessableError`.
    """
    with _source_folder(src, below) as source:
        if source is None:
            return
        dst.mkdir(parents=True, exist_ok=True)
        target = os.open(dst, _FOLDER)
        try:
            _copy_folder(source, target, src / below, ignore, links, _MAX_DEPTH)
        finally:
            os.close(target)


@contextlib.contextmanager
def _source_folder(src: Path, below: str) -> Generator[int | None]:
    """Yield the fd of `src/below`, None when `below` is not reached through folders."""
    if not below:
        fd = os.open(src, os.O_RDONLY | os.O_DIRECTORY)
    else:
        try:
            with open_parent(src, below) as (parent, name):
                fd = os.open(name, _FOLDER, dir_fd=parent)
        except OSError as exc:
            if exc.errno not in NOT_THERE:
                raise
            yield None
            return
    try:
        yield fd
    finally:
        os.close(fd)


def _copy_folder(
    source: int, target: int, here: Path, ignore: Ignore, links: Links, depth: int
) -> None:
    """Copy the entries of one folder, and `depth` more levels below it."""
    names = os.listdir(source)
    skipped = set(ignore(str(here), names))
    for name in names:
        if name not in skipped:
            _copy_entry(source, target, name, here / name, ignore, links, depth)
    # Last, as writing the entries moves the times and a mode may forbid it.
    _copy_metadata(source, target)


def _copy_entry(
    source: int,
    target: int,
    name: str,
    here: Path,
    ignore: Ignore,
    links: Links,
    depth: int,
) -> None:
    with contextlib.ExitStack() as held:
        # Only the source is the guest's, an error writing the copy propagates.
        try:
            found = os.stat(name, dir_fd=source, follow_symlinks=False)
            if stat.S_ISDIR(found.st_mode):
                folder = os.open(name, _FOLDER, dir_fd=source)
                held.callback(os.close, folder)
            elif stat.S_ISREG(found.st_mode):
                file = held.enter_context(open_regular(name, dir_fd=source))
            elif stat.S_ISLNK(found.st_mode) and links == "keep":
                link = os.readlink(name, dir_fd=source)
            else:
                return
        except OSError as exc:
            if exc.errno not in _VANISHED:
                raise
            return

        if stat.S_ISDIR(found.st_mode):
            if depth == 0:
                msg = f"The project nests folders more than {_MAX_DEPTH} levels deep"
                raise UnprocessableError(msg)
            with contextlib.suppress(FileExistsError):
                os.mkdir(name, 0o700, dir_fd=target)
            copied = os.open(name, _FOLDER, dir_fd=target)
            held.callback(os.close, copied)
            _copy_folder(folder, copied, here, ignore, links, depth - 1)
        elif stat.S_ISREG(found.st_mode):
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            with os.fdopen(os.open(name, flags, 0o600, dir_fd=target), "wb") as copied:
                shutil.copyfileobj(file, copied)
                copied.flush()
                _copy_metadata(file.fileno(), copied.fileno())
        else:
            os.symlink(link, name, dir_fd=target)
            times = (found.st_atime_ns, found.st_mtime_ns)
            os.utime(name, ns=times, dir_fd=target, follow_symlinks=False)


def _copy_metadata(source: int, target: int) -> None:
    """Copy mode, times and xattrs, which mark guest pseudo-links."""
    # BSD file flags cannot be set on a descriptor, and `copystat` tries them last.
    unsettable = (TypeError,) if hasattr(os, "chflags") else ()
    with contextlib.suppress(*unsettable):
        # The stub knows only paths, every call in it takes a descriptor too.
        shutil.copystat(source, target)  # ty: ignore[invalid-argument-type]
