"""A private view of an untrusted record, whose files no guest can swap.

DuckDB opens a record's files by path on every query, and a guest can put a link
there at any time. So a record is opened through a directory of hard links that only
this process writes, and each file stays the one that was checked.
"""

from __future__ import annotations

import errno
import fcntl
import os
import shutil
import stat
import tempfile
import threading
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from recordstats.confine import allowed_target
from recordstats.errors import (
    CorruptRecordError,
    RecordReadError,
    RecordUnavailableError,
)

if TYPE_CHECKING:
    from collections.abc import Callable

_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FILE_FLAGS = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
_LOCK = ".lock"
_MANIFEST = "manifest.json"
_LINK_ROOT_PINS = ".pins"

_lock = threading.Lock()
_root: Callable[[], Path] | None = None
_homes: dict[Path, Path] = {}  # this process's directory in each root it used


def set_record_pin_dir(root: Callable[[], Path] | None) -> None:
    """Set where this process keeps its private views of opened records.

    It is asked for on every open, as it may change. It belongs on the records'
    filesystem, as files are copied across filesystems, and out of the guests' reach.
    Without one the system's temp directory is used. The files of a link root on
    another filesystem are pinned in its own `.pins`.
    """
    global _root  # noqa: PLW0603  # process-wide by design, like the cache
    _root = root


def _sweep(root: Path) -> None:
    """Remove the views of processes that died, whose lock is free."""
    for lock in root.glob(f"*/{_LOCK}"):
        with suppress(OSError), lock.open("rb") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            shutil.rmtree(lock.parent, ignore_errors=True)


def private_dir() -> Path:
    """Return this process's directory in the pin dir, for files no guest may write.

    It is locked for as long as the process lives. A later process removes it.
    """
    fallback = Path(tempfile.gettempdir(), f"recordstats-{os.getuid()}")
    return _home(_root() if _root is not None else fallback)


def _home(root: Path) -> Path:
    """Return this process's locked directory in `root`, made on first use."""
    with _lock:
        if root not in _homes:
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
            _sweep(root)
            home = Path(tempfile.mkdtemp(dir=root))
            # Locked under another name first, so no sweep finds it unlocked.
            fd = os.open(home / "lock", os.O_RDWR | os.O_CREAT, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
            (home / "lock").rename(home / _LOCK)
            _homes[root] = home
        return _homes[root]


@dataclass
class PinnedView:
    """The private view at `path` of the record at `source`."""

    source: Path
    path: Path
    # Links to store files that were not there, which the view then lacks for good.
    missing: list[Path] = field(default_factory=list)
    # Where the files of a link root on another filesystem are pinned, by link root.
    spares: dict[Path, Path] = field(default_factory=dict)

    @property
    def spill(self) -> Path:
        """Where DuckDB spills while reading the view.

        It is next to the view, as datarecord lists the view's directory.
        """
        return self.path.with_name(f"{self.path.name}.spill")

    def spare(self, root: Path) -> Path:
        """Return the view's own directory on the filesystem of the link root `root`."""
        if root not in self.spares:
            home = _home(root / _LINK_ROOT_PINS)
            self.spares[root] = Path(tempfile.mkdtemp(dir=home))
        return self.spares[root]

    def remove(self) -> None:
        """Remove the view, its spill and what it pinned on other filesystems."""
        for path in (self.path, self.spill, *self.spares.values()):
            shutil.rmtree(path, ignore_errors=True)


def pin_record(record_dir: Path) -> PinnedView:
    """Return a private view of the record at `record_dir`, for the caller to remove.

    A record with a link out of itself and the link roots is a `CorruptRecordError`,
    a view that cannot be written a `RecordUnavailableError`.
    """
    # Opened before it is resolved, so a link swapped in for the record is refused.
    fd = _open(record_dir, _DIR_FLAGS)
    source = record_dir.resolve()
    try:
        try:
            view = PinnedView(source, Path(tempfile.mkdtemp(dir=private_dir())))
        except OSError as exc:
            raise _unavailable() from exc
        try:
            _pin_dir(fd, source, view.path, view)
        except FileNotFoundError as exc:
            view.remove()
            msg = "the stored record changed while it was opened"
            raise RecordReadError(msg) from exc
        except OSError as exc:
            view.remove()
            raise _unavailable() from exc
        except BaseException:
            view.remove()
            raise
    finally:
        os.close(fd)
    return view


def _pin_dir(
    fd: int, source: Path, dest: Path, view: PinnedView, root: Path | None = None
) -> None:
    """Pin the entries of the open directory `fd`, which was found at `source`.

    `root` is the link root it is in, if any.
    """
    for name in os.listdir(fd):
        mode = os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode
        if stat.S_ISLNK(mode):
            link = source / os.readlink(name, dir_fd=fd)
            target, inside = allowed_target(link, view.source)
            if inside == view.source:
                (dest / name).symlink_to(view.path / target.relative_to(inside))
            else:
                _pin_linked(source / name, target, inside, dest / name, view)
        elif stat.S_ISDIR(mode):
            # A record has no deeper directories, and a guest can nest them at will.
            if dest != view.path:
                continue
            child = _open(name, _DIR_FLAGS, fd)
            try:
                (dest / name).mkdir()
                _pin_dir(child, source / name, dest / name, view)
            finally:
                os.close(child)
        elif _is_read(dest / name, view):
            _pin_file(fd, name, dest / name, view, root)


def _is_read(dest: Path, view: PinnedView) -> bool:
    """Whether datarecord opens `dest`. A copy of any other file could fill the disk."""
    return dest.suffix == ".parquet" or dest == view.path / _MANIFEST


def _pin_linked(
    link: Path, target: Path, root: Path, dest: Path, view: PinnedView
) -> None:
    """Pin the `target` of `link` in the link root `root` as `dest`.

    No link is followed on the way. A guest can write to a link root, so a link to it
    would be no safer than one out.
    """
    *parents, name = target.relative_to(root).parts or (".",)
    try:
        fd = _open(root, _DIR_FLAGS)
        try:
            for parent in parents:
                child = _open(parent, _DIR_FLAGS, fd)
                os.close(fd)
                fd = child
            mode = os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode
            if not stat.S_ISDIR(mode):
                if _is_read(dest, view):
                    _pin_file(fd, name, dest, view, root)
                return
            # A record has no deeper directories, and links between them can loop.
            if dest.parent != view.path:
                return
            child = _open(name, _DIR_FLAGS, fd)
        finally:
            os.close(fd)
    except FileNotFoundError:
        view.missing.append(link)
        return
    try:
        dest.mkdir()
        _pin_dir(child, target, dest, view, root)
    finally:
        os.close(child)


def _pin_file(
    fd: int, name: str, dest: Path, view: PinnedView, root: Path | None
) -> None:
    # A hard link can still be rewritten in place, safe only for a parquet file, as it
    # names no other file.
    if dest.suffix == ".parquet":
        with suppress(OSError):
            _link(fd, name, dest)
            return
        if root is not None:
            # A store can be a volume of its own, and its files are large to copy.
            with suppress(OSError):
                pinned = view.spare(root) / dest.relative_to(view.path)
                pinned.parent.mkdir(exist_ok=True)
                _link(fd, name, pinned)
                dest.symlink_to(pinned)
                return
    opened = _open(name, _FILE_FLAGS, fd)
    with os.fdopen(opened, "rb") as src:
        if not stat.S_ISREG(os.fstat(opened).st_mode):
            raise _swapped()
        with dest.open("xb") as out:
            shutil.copyfileobj(src, out, 1 << 20)


def _link(fd: int, name: str, dest: Path) -> None:
    os.link(name, dest, src_dir_fd=fd, follow_symlinks=False)
    if not stat.S_ISREG(dest.lstat().st_mode):
        raise _swapped()


def _open(name: str | Path, flags: int, fd: int | None = None) -> int:
    try:
        return os.open(name, flags, dir_fd=fd)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise _swapped() from exc
        raise


def _unavailable() -> RecordUnavailableError:
    return RecordUnavailableError("the stored record could not be opened, try again")


def _swapped() -> CorruptRecordError:
    return CorruptRecordError("the stored record is malformed: it holds a special file")
