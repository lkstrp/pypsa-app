"""Per-project view directories over the roots the workdir links into.

A project's workdir holds absolute symlinks into the run-files store. A view is
`<root>/.views/<key>`, hardlinks to only the objects this workdir links to, mounted
read-only at the root's own guest path so those links resolve. `<key>.lock` beside it
records the workdir, so a sweep can tell whether the view is still wanted.
No microVM import, since the worker sweeps views too.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import logging
import os
import re
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from runner._control import APP_DIR
from runner._dirwalk import dir_at, walk
from runner._models import ViewRootStatus

if TYPE_CHECKING:
    from collections.abc import Collection, Generator, Iterator

logger = logging.getLogger(__name__)

VIEWS_DIRNAME = ".views"

# A view's directory or its lock file.
_ENTRY = re.compile(r"([0-9a-f]{16})(\.lock)?")
_LOCK_FLAGS = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
_RECORD_MAX_BYTES = 64 * 1024
# How long a view of a folder outside every project outlives its last build.
_UNOWNED_GRACE_S = 86400

# Workdir entries whose links are not the project's own.
_SKIPPED = frozenset({".snakemake", ".git", APP_DIR})


@dataclass(frozen=True)
class ViewRoot:
    """A host directory whose objects a workdir links to, `name` telling which."""

    name: Literal["store"]
    root: Path


def view_key(cwd: Path) -> str:
    """Return the first 16 hex characters of the SHA-256 of the resolved workdir."""
    return hashlib.sha256(str(cwd.resolve()).encode()).hexdigest()[:16]


def _workdir_links(cwd: Path) -> Iterator[Path]:
    """Every symlink under `cwd`, without following links, skipping `_SKIPPED`."""
    for dirpath, dirnames, filenames in os.walk(cwd, followlinks=False):
        here = Path(dirpath)
        dirnames[:] = [d for d in dirnames if d not in _SKIPPED]
        for name in (*dirnames, *filenames):
            if name not in _SKIPPED and (here / name).is_symlink():
                yield here / name


def _wanted(cwd: Path, root: Path) -> dict[Path, Path]:
    """Relative path within `root` to the real file, for everything `cwd` links to."""
    wanted: dict[Path, Path] = {}
    for link in _workdir_links(cwd):
        target = Path(os.path.realpath(link))
        if not target.exists() or not target.is_relative_to(root):
            continue
        rel = target.relative_to(root)
        if rel.parts and rel.parts[0] == VIEWS_DIRNAME:
            continue
        if target.is_dir():
            for dirpath, _, filenames in os.walk(target, followlinks=False):
                for name in filenames:
                    src = Path(dirpath) / name
                    if src.is_symlink():
                        continue
                    wanted[src.relative_to(root)] = src
        else:
            wanted[rel] = target
    return wanted


def _clear_symlinked_parents(view: Path, rel: Path) -> None:
    """Unlink any symlink among the directories between `view` and `rel`'s file."""
    here = view
    for part in rel.parts[:-1]:
        here = here / part
        if here.is_symlink():
            here.unlink()
        if not here.exists():
            return


def _sync(view: Path, wanted: dict[Path, Path]) -> None:
    """Make `view` hold exactly the hardlinks `wanted` names.

    The view is writable by a run, so nothing here follows a link inside it: planted
    symlinks are unlinked, never written through, and pruned.
    """
    for rel, src in wanted.items():
        _clear_symlinked_parents(view, rel)
        dst = view / rel
        if not dst.is_symlink() and dst.exists() and dst.samefile(src):
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.unlink(missing_ok=True)
        os.link(src, dst)
    for dirpath, dirnames, filenames in os.walk(view, topdown=False):
        here = Path(dirpath)
        for name in filenames:
            if (here / name).relative_to(view) not in wanted:
                (here / name).unlink()
        for name in dirnames:
            if (here / name).is_symlink():
                (here / name).unlink()
        if here != view and not any(here.iterdir()):
            here.rmdir()


def _is_at(fd: int, path: str | Path, dir_fd: int | None) -> bool:
    """Whether `fd` is still the file at `path`."""
    try:
        there = os.stat(path, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return os.path.samestat(os.fstat(fd), there)


@contextlib.contextmanager
def _view_lock(
    path: str | Path, *, dir_fd: int | None = None, wait: bool = True
) -> Generator[int]:
    """Lock the view's lock file, yielding its descriptor.

    A sweep removes lock files, so a lock on one no longer at `path` is taken again.
    Without `wait` a held lock raises `BlockingIOError`.
    """
    operation = fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB
    while True:
        fd = os.open(path, _LOCK_FLAGS, 0o666, dir_fd=dir_fd)
        try:
            fcntl.flock(fd, operation)
            if _is_at(fd, path, dir_fd):
                yield fd
                return
        finally:
            os.close(fd)


def build_views(cwd: Path, roots: list[ViewRoot]) -> dict[Path, Path]:
    """Build each root's view for `cwd`, returning root to view directory.

    A dangling or out-of-root link adds nothing, and entries no longer linked are
    removed. Blocking, so a caller on an event loop runs it in a thread.
    """
    key = view_key(cwd)
    record = os.fsencode(cwd.resolve())
    views: dict[Path, Path] = {}
    for entry in roots:
        root = entry.root.resolve()
        base = root / VIEWS_DIRNAME
        view = base / key
        base.mkdir(parents=True, exist_ok=True)
        with _view_lock(base / f"{key}.lock") as fd:
            # Written on every call: the file's mtime is the view's last build.
            # In this order a failed write keeps the record a sweep goes by.
            os.pwrite(fd, record, 0)
            os.ftruncate(fd, len(record))
            view.mkdir(exist_ok=True)
            _sync(view, _wanted(cwd, root))
        views[entry.root] = view
    return views


def _recorded_path(lock_fd: int) -> Path | None:
    """Return the path the lock file records, None if it holds none."""
    if not stat.S_ISREG(os.fstat(lock_fd).st_mode):
        return None
    path = Path(os.fsdecode(os.pread(lock_fd, _RECORD_MAX_BYTES, 0)))
    return path if path.is_absolute() else None


def _is_directory(path: Path) -> bool:
    try:
        return stat.S_ISDIR(path.stat().st_mode)
    except (FileNotFoundError, NotADirectoryError, ValueError):
        return False


def _is_same_file(st: os.stat_result, path: Path) -> bool:
    try:
        return os.path.samestat(st, path.lstat())
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENAMETOOLONG):
            return False
        raise


def _clear_view(base_fd: int, key: str, root: Path | None) -> None:
    """Remove the view `key`, or with `root` only the entries no longer its files.

    A run can have shaped the view, so this goes through descriptors and follows no
    symlink.
    """
    failed: list[OSError] = []
    for stack, dir_fd in walk(key, failed.append, dir_fd=base_fd):
        rel = Path(*(d.name for d in stack[1:]))
        for name in stack[-1].names:
            try:
                st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
                if stat.S_ISDIR(st.st_mode):
                    if root is None:
                        os.rmdir(name, dir_fd=dir_fd)
                elif root is None or not _is_same_file(st, root / rel / name):
                    os.unlink(name, dir_fd=dir_fd)
            except FileNotFoundError:
                continue
            except OSError as exc:
                failed.append(exc)
    if failed:
        raise failed[0]
    if root is None:
        os.rmdir(key, dir_fd=base_fd)


def _sweep_view(
    base_fd: int,
    key: str,
    root: Path,
    projects: list[Path] | None,
    now: float,
) -> bool:
    """Prune or remove one view under its lock, returning whether it was removed."""
    lock = f"{key}.lock"
    removed = False
    with _view_lock(lock, dir_fd=base_fd, wait=False) as fd:
        record = _recorded_path(fd)
        workdir = record if record and _is_directory(record) else None
        unwanted = workdir is None or (
            projects is not None
            and not any(workdir.is_relative_to(p) for p in projects)
            and now - os.fstat(fd).st_mtime > _UNOWNED_GRACE_S
        )
        try:
            try:
                mode = os.stat(key, dir_fd=base_fd, follow_symlinks=False).st_mode
            except FileNotFoundError:
                mode = None
            if mode is not None and not stat.S_ISDIR(mode):
                os.unlink(key, dir_fd=base_fd)
            elif mode is not None:
                _clear_view(base_fd, key, None if unwanted else root)
                removed = unwanted
            if unwanted:
                os.unlink(lock, dir_fd=base_fd)
        except OSError:
            logger.warning(
                "Sweep: view %s under %s of workdir %s could not be swept",
                key,
                root,
                record,
                exc_info=True,
            )
    return removed


def sweep_views(
    root: Path, *, projects: Collection[Path] | None = None, now: float | None = None
) -> int:
    """Sweep the views under `root`, returning how many view directories went.

    A view goes, with its lock file, when the workdir its lock records is no directory
    anymore, and with `projects` also when that workdir is in none of them and the
    view was last built over a day ago. A kept view loses each entry that is no longer
    the file at its path under `root`, which would keep a deleted object on disk. A
    view a build holds is skipped.
    """
    now = time.time() if now is None else now
    real = None if projects is None else [Path(os.path.realpath(p)) for p in projects]
    removed = 0
    try:
        with dir_at(root, VIEWS_DIRNAME) as base_fd:
            entries = os.listdir(base_fd)  # noqa: PTH208 - pathlib takes no descriptor
            for key in {m[1] for name in entries if (m := _ENTRY.fullmatch(name))}:
                try:
                    removed += _sweep_view(base_fd, key, root, real, now)
                except BlockingIOError:
                    continue
                except OSError:
                    logger.warning(
                        "Sweep: view %s under %s could not be swept",
                        key,
                        root,
                        exc_info=True,
                    )
    except FileNotFoundError:
        return 0
    return removed


def _check_root(entry: ViewRoot) -> ViewRootStatus:
    """Confirm `entry.root` is a directory this host can hardlink into."""
    path = str(entry.root)
    if not entry.root.is_dir():
        return ViewRootStatus(
            name=entry.name, path=path, ok=False, detail="not a directory"
        )
    base = entry.root / VIEWS_DIRNAME
    probe = base / f".probe-{os.getpid()}"
    link = base / f".probe-{os.getpid()}.link"
    try:
        base.mkdir(exist_ok=True)
        probe.touch()
        os.link(probe, link)
    except OSError as exc:
        detail = f"cannot hardlink under {VIEWS_DIRNAME}: {exc}"
        return ViewRootStatus(name=entry.name, path=path, ok=False, detail=detail)
    finally:
        probe.unlink(missing_ok=True)
        link.unlink(missing_ok=True)
    return ViewRootStatus(name=entry.name, path=path, ok=True)


def check_view_roots(roots: list[ViewRoot]) -> list[ViewRootStatus]:
    """Check each root exists and takes a hardlink under `.views/`, probes removed."""
    return [_check_root(entry) for entry in roots]
