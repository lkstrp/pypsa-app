"""Reading a workdir file that a guest may swap or rewrite at any time."""

from __future__ import annotations

import fcntl
import os
import shutil
import stat
import tempfile
import threading
import weakref
from collections import OrderedDict
from contextlib import contextmanager
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

from pypsa_app.backend.errors import UnavailableError, UnprocessableError
from recordstats import private_dir
from runner.contentstore import stream_digest

if TYPE_CHECKING:
    from collections.abc import Generator


class FileChangedError(OSError):
    """The file at a checked path changed identity before it could be opened."""


def open_verified(resolved: Path) -> BinaryIO:
    """Open a resolved path for reading, refusing a symlink swapped in after the check.

    Compares the lstat and fstat inodes around an `O_NOFOLLOW` open.
    """
    st = resolved.lstat()
    if not stat.S_ISREG(st.st_mode):
        msg = "not a regular file"
        raise FileChangedError(msg)
    fd = os.open(resolved, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        opened = os.fstat(fd)
    except BaseException:
        os.close(fd)
        raise
    if (opened.st_dev, opened.st_ino) != (st.st_dev, st.st_ino):
        os.close(fd)
        msg = "the file changed while being opened"
        raise FileChangedError(msg)
    return os.fdopen(fd, "rb")


def _cloned(src: BinaryIO, out: BinaryIO) -> bool:
    """Whether `out` now shares the blocks of `src`, as XFS and Btrfs can."""
    if (clone := getattr(fcntl, "FICLONE", None)) is None:
        return False
    try:
        fcntl.ioctl(out, clone, src.fileno())
    except OSError:
        return False
    return True


class _Private:
    """A file no guest can write."""

    def __init__(self, path: Path) -> None:
        self.path = path

    @cached_property
    def digest(self) -> str:
        """The sha256 of the file's bytes, read on first use."""
        with self.path.open("rb") as handle:
            return stream_digest(handle)


class _Copy(_Private):
    """A private copy of one file, removed with the last reference to it."""

    def __init__(self, src: BinaryIO, suffix: str) -> None:
        # Beside the pinned records, which has room for a project's files and can
        # often share their blocks.
        scratch = tempfile.mkdtemp(prefix="read-", dir=private_dir())
        weakref.finalize(self, shutil.rmtree, scratch, ignore_errors=True)
        super().__init__(Path(scratch) / f"source{suffix}")
        with self.path.open("wb") as out:
            if not _cloned(src, out):
                shutil.copyfileobj(src, out, 1 << 20)


# The copies last kept, by path and stamp.
_KEPT_COPIES = 2
_kept: OrderedDict[tuple[object, ...], _Copy] = OrderedDict()
_kept_lock = threading.Lock()
# Held while a kept copy is written. Only another kept copy waits for it.
_writing = threading.Lock()


def _kept_copy(key: tuple[object, ...]) -> _Copy | None:
    with _kept_lock:
        copy = _kept.get(key)
        # A temp cleaner may have removed a kept copy.
        if copy is None or not copy.path.exists():
            return None
        _kept.move_to_end(key)
        return copy


def _copy_of(src: BinaryIO, resolved: Path, suffix: str, *, keep: bool) -> _Copy:
    if not keep:
        return _Copy(src, suffix)
    st = os.fstat(src.fileno())
    # A guest can set the mtime back, but not the ctime.
    key = (resolved, st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    if (copy := _kept_copy(key)) is not None:
        return copy
    with _writing:
        # Another reader may have written it meanwhile.
        if (copy := _kept_copy(key)) is not None:
            return copy
        with _kept_lock:
            # Dropped first, so their space is free for the new one.
            while len(_kept) >= _KEPT_COPIES:
                _kept.popitem(last=False)
        copy = _Copy(src, suffix)
        with _kept_lock:
            _kept[key] = copy
        return copy


def _private(resolved: Path, name: str, *, keep: bool) -> _Private:
    """Copy `resolved` as `private_copy` says, unless it is private already."""
    unwritable = f"{name} could not be copied for reading"
    try:
        if resolved.is_relative_to(private_dir()):
            return _Private(resolved)
    except OSError as exc:
        raise UnavailableError(unwritable) from exc
    try:
        src = open_verified(resolved)
    except OSError as exc:
        msg = f"{name} could not be read"
        raise UnprocessableError(msg) from exc
    try:
        with src:
            suffix = (resolved.suffix or Path(name).suffix).lower()
            return _copy_of(src, resolved, suffix, keep=keep)
    except OSError as exc:
        raise UnavailableError(unwritable) from exc


@contextmanager
def private_copy(resolved: Path, name: str, *, keep: bool = False) -> Generator[Path]:
    """Yield a copy of `resolved` that no guest can write.

    For a file that is checked and then opened again by a library. A file in the
    content store is copied too, since a run VM can write there. `name` is what a
    failure calls the file. The copy has the lowercased suffix, taken from `name` for
    a content store file, which has none. `keep` leaves the
    copy for the next read of the unchanged file, else it is removed after the block.
    A path that is such a copy already is yielded as it is.

    A source that cannot be opened is an `UnprocessableError`, a copy that cannot be
    written an `UnavailableError`.
    """
    copy = _private(resolved, name, keep=keep)
    yield copy.path


@contextmanager
def hashed_copy(
    resolved: Path, name: str, *, keep: bool = False
) -> Generator[tuple[Path, str]]:
    """`private_copy`, with the sha256 of the bytes the copy holds."""
    copy = _private(resolved, name, keep=keep)
    try:
        digest = copy.digest
    except OSError as exc:
        msg = f"{name} could not be copied for reading"
        raise UnavailableError(msg) from exc
    yield copy.path, digest
