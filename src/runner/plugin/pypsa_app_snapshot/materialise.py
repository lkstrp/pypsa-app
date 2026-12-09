"""Rebuild a workdir from a snapshot, linking blobs into a shared tier."""

from __future__ import annotations

import json
import os
import shutil
import stat
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from . import gitbundle
from .client import StoreError
from .rules import (
    OLD_MTIME_NS,
    holds_excluded,
    is_copied,
    is_excluded,
    link_destination,
)
from .uses import touch_use
from .walk import (
    fs_now_ns,
    hash_file,
    load_other,
    load_state,
    save_state,
    tier_object,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from .client import EntryRow, FileRow, Snapshot, SnapshotStore

_DEFAULT_MODE = 0o644
_LINK_ENTRY = 5


@dataclass(frozen=True)
class Materialised:
    linked: int
    copied: int
    fetched: int
    kept: int = 0
    adopted: int = 0
    refused: int = 0


def fetch_blob(store: SnapshotStore, tier: Path, digest: str, size: int | None) -> None:
    """Download a blob into the tier, verified whole, stamped `OLD_MTIME_NS`."""
    dest = tier_object(tier, digest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=dest.parent, prefix=".fetch-")
    os.close(fd)
    tmp = Path(name)
    try:
        store.fetch(digest, tmp)
        if (size is not None and tmp.stat().st_size != size) or hash_file(
            tmp
        ) != digest:
            msg = f"blob {digest} did not match its hash"
            raise StoreError(msg)
        tmp.chmod(0o444)
        os.utime(tmp, ns=(OLD_MTIME_NS, OLD_MTIME_NS))
        tmp.replace(dest)
        touch_use(tier, digest)
    finally:
        tmp.unlink(missing_ok=True)


def _fetch_missing(
    store: SnapshotStore,
    tier: Path,
    blobs: dict[str, int | None],
    progress: Callable[[int, int], None] | None,
    jobs: int,
) -> int:
    missing = {d: n for d, n in blobs.items() if not tier_object(tier, d).exists()}
    done = 0
    if progress:
        progress(0, len(missing))
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        futures = [
            pool.submit(fetch_blob, store, tier, d, n) for d, n in missing.items()
        ]
        for future in as_completed(futures):
            future.result()
            done += 1
            if progress:
                progress(done, len(missing))
    return len(missing)


def fetch_lazy(
    workdir: Path, tier: Path, store: SnapshotStore, *, jobs: int = 8
) -> int:
    """Fetch the missing blobs of the walk state's links into the tier, never
    touching `workdir`."""
    _written, entries = load_state(workdir)
    blobs: dict[str, int | None] = {
        entry[3]: entry[1]
        for entry in entries.values()
        if len(entry) == _LINK_ENTRY and not tier_object(tier, entry[3]).exists()
    }
    return _fetch_missing(store, tier, blobs, None, jobs)


def _remove_stale(workdir: Path, keep: set[str], only: set[str] | None) -> None:
    """Remove the paths outside `keep`, or with `only` just those it names."""

    def scan(directory: Path, prefix: str) -> bool:
        """Whether `directory` still holds something."""
        with os.scandir(directory) as it:
            children = sorted(it, key=lambda e: e.name)
        # An empty directory nothing here emptied is not ours to remove.
        holds = (
            only is not None and not children and prefix.removesuffix("/") not in only
        )
        for entry in children:
            rel = f"{prefix}{entry.name}"
            if is_excluded(rel):
                holds = True
            elif entry.is_dir(follow_symlinks=False):
                if scan(Path(entry.path), f"{rel}/"):
                    holds = True
                else:
                    Path(entry.path).rmdir()
            elif rel in keep or (only is not None and rel not in only):
                holds = True
            else:
                Path(entry.path).unlink()
        return holds

    scan(workdir, "")


def _place(row: FileRow, workdir: Path, tier: Path, *, copy: bool) -> None:
    dest = workdir / row.path
    if dest.is_symlink() or dest.is_file():
        dest.unlink()
    elif dest.is_dir():
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    touch_use(tier, row.hash)
    blob = tier_object(tier, row.hash)
    if copy:
        shutil.copyfile(blob, dest)
        dest.chmod(row.mode if row.mode is not None else _DEFAULT_MODE)
        if row.mtime_ns is not None:
            os.utime(dest, ns=(row.mtime_ns, row.mtime_ns))
        return
    dest.symlink_to(blob.absolute())
    if row.mtime_ns is not None:
        os.utime(dest, ns=(row.mtime_ns, row.mtime_ns), follow_symlinks=False)


def _place_shared(
    row: FileRow,
    workdir: Path,
    tier: Path,
    first_copy: dict[tuple[str, int | None, int | None], Path],
    tracked: set[str],
    *,
    copy: bool,
) -> None:
    """Link an executable copy to the first copy of its blob, mode and mtime.

    Tracked and `.snakemake` copies stay independent, as they are rewritten in place.
    """
    if not copy or is_copied(row.path, tracked):
        _place(row, workdir, tier, copy=copy)
        return
    key = (row.hash, row.mode, row.mtime_ns)
    first = first_copy.get(key)
    if first is not None and _link_copy(row, first, workdir):
        return
    _place(row, workdir, tier, copy=True)
    first_copy.setdefault(key, workdir / row.path)


def _link_copy(row: FileRow, first: Path, workdir: Path) -> bool:
    """Hardlink `row`'s path to the first copy of its blob, false when linking fails."""
    dest = workdir / row.path
    if dest.is_symlink() or dest.is_file():
        dest.unlink()
    elif dest.is_dir():
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(first, dest)
    except OSError:
        return False
    return True


def _is_kept(
    row: FileRow,
    entry: list[Any] | None,
    workdir: Path,
    tier: Path,
    written_ns: int,
    *,
    copy: bool,
) -> bool:
    """Whether the path already holds the row, by its walk state entry and `lstat`."""
    if (
        entry is None
        or entry[3:4] != [row.hash]
        or entry[1] != row.size
        or (row.mtime_ns is not None and entry[2] != row.mtime_ns)
    ):
        return False
    try:
        st = (workdir / row.path).lstat()
    except OSError:
        return False
    if copy:
        return (
            stat.S_ISREG(st.st_mode)
            and entry[0] != 0
            and entry[:3] == [st.st_ino, st.st_size, st.st_mtime_ns]
            and st.st_mtime_ns < written_ns
            and (row.mode is None or stat.S_IMODE(st.st_mode) == row.mode)
        )
    dest = workdir / row.path
    blob = tier_object(tier, row.hash).absolute()
    return (
        stat.S_ISLNK(st.st_mode)
        and len(entry) == _LINK_ENTRY
        and entry[4] == row.mode
        and entry[2] == st.st_mtime_ns
        and Path(os.path.normpath(dest.absolute().parent / dest.readlink())) == blob
    )


def _adopt(row: FileRow, workdir: Path, tier: Path) -> bool:
    """Copy the on-disk file of `row` into the tier when it holds the row's bytes."""
    src = workdir / row.path
    try:
        st = src.lstat()
    except OSError:
        return False
    if not stat.S_ISREG(st.st_mode) or st.st_size != row.size:
        return False
    if hash_file(src) != row.hash:
        return False
    dest = tier_object(tier, row.hash)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        touch_use(tier, row.hash)
        return True
    fd, name = tempfile.mkstemp(dir=dest.parent, prefix=".adopt-")
    os.close(fd)
    tmp = Path(name)
    try:
        shutil.copyfile(src, tmp)
        os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
        tmp.chmod(0o444)
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)
    touch_use(tier, row.hash)
    return True


def _inside(workdir: Path, resolved: str) -> bool:
    """Whether `resolved` stays under the workdir once its folders and links resolve.

    A file link into the tier is how a blob sits in the tree, so only the folders on
    the way and a final folder must stay inside.
    """
    root = Path(os.path.realpath(workdir))
    real = Path(os.path.realpath(workdir / resolved))
    parent = Path(os.path.realpath((workdir / resolved).parent))
    return parent.is_relative_to(root) and (
        real.is_relative_to(root) or not real.is_dir()
    )


def _parent_is_plain(workdir: Path, path: str) -> bool:
    """Whether no link sits among the folders above `path`."""
    parent = (workdir / path).parent
    expected = Path(os.path.realpath(workdir)) / parent.relative_to(workdir)
    return Path(os.path.realpath(parent)) == expected


def _place_entry(entry: EntryRow, workdir: Path) -> bool:
    """Create the folder or relative link `entry` names, False when it is refused."""
    dest = workdir / entry.path
    if holds_excluded(entry.path) or not _parent_is_plain(workdir, entry.path):
        return False
    if entry.kind == "dir":
        if dest.is_symlink() or (dest.exists() and not dest.is_dir()):
            dest.unlink()
        dest.mkdir(parents=True, exist_ok=True)
        if entry.mode is not None:
            dest.chmod(entry.mode & 0o777)
        return True
    target = entry.target
    resolved = None if target is None else link_destination(entry.path, target)
    if target is None or resolved is None or not _inside(workdir, resolved):
        return False
    if dest.is_symlink() and str(dest.readlink()) == target:
        return True
    if dest.is_symlink() or dest.is_file():
        dest.unlink()
    elif dest.exists():
        # What is left in the folder is what the prune kept, never ours to delete.
        if any(dest.iterdir()):
            return False
        dest.rmdir()
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.symlink_to(target)
    return True


def _place_entries(
    rows: list[EntryRow], workdir: Path
) -> tuple[dict[str, list[Any]], int]:
    """Place every folder and link, returning the walk-state rows and refused count."""
    other: dict[str, list[Any]] = {}
    refused = 0
    for entry in sorted(rows, key=lambda e: e.path):
        if _place_entry(entry, workdir):
            other[entry.path] = (
                ["dir"] if entry.kind == "dir" else ["link", entry.target]
            )
        else:
            refused += 1
    return other, refused


def materialise(  # noqa: PLR0913, PLR0915
    snapshot: Snapshot,
    workdir: Path,
    tier: Path,
    store: SnapshotStore,
    *,
    progress: Callable[[int, int], None] | None = None,
    jobs: int = 8,
    lazy: Callable[[FileRow], bool] | None = None,
    prune: Literal["all", "known"] = "all",
) -> Materialised:
    """Make `workdir` hold the snapshot's files and git state, touching only the rows
    that differ.

    A placed row stays, a file on disk with the row's bytes joins the tier instead of
    being fetched, and a linked row `lazy` selects is placed dangling. `prune` is `all`
    for every path outside the snapshot, `known` for those the walk state knows.
    """
    workdir.mkdir(parents=True, exist_ok=True)
    started = fs_now_ns(workdir)
    written_ns, known = load_state(workdir)
    header = snapshot.header
    fetched = 0
    tracked: set[str] = set()
    if header.bundle_hash:
        bundle = tier_object(tier, header.bundle_hash)
        if not bundle.exists():
            fetch_blob(store, tier, header.bundle_hash, None)
            fetched += 1
        tracked = gitbundle.restore(
            workdir, bundle, header.origin_url, header.pinned_ref
        )

    plan: list[tuple[FileRow, bool, bool]] = []  # row, copy, kept
    blobs: dict[str, int | None] = {}
    adopted = 0
    for row in snapshot.files:
        copy = is_copied(row.path, tracked) or bool((row.mode or 0) & 0o111)
        kept = _is_kept(row, known.get(row.path), workdir, tier, written_ns, copy=copy)
        plan.append((row, copy, kept))
        if kept and copy:
            continue
        if tier_object(tier, row.hash).exists():
            continue
        if not kept and _adopt(row, workdir, tier):
            adopted += 1
        elif not (not copy and lazy is not None and lazy(row)):
            blobs[row.hash] = row.size
    fetched += _fetch_missing(store, tier, blobs, progress, jobs)

    _remove_stale(
        workdir,
        {f.path for f in snapshot.files} | {e.path for e in snapshot.entries},
        None if prune == "all" else set(known) | set(load_other(workdir)),
    )
    linked = copied = nkept = 0
    entries: dict[str, list[Any]] = {}
    first_copy: dict[tuple[str, int | None, int | None], Path] = {}
    for row, copy, kept in plan:
        if kept:
            nkept += 1
            entries[row.path] = known[row.path]
            continue
        _place_shared(row, workdir, tier, first_copy, tracked, copy=copy)
        if copy:
            copied += 1
            st = (workdir / row.path).stat()
            entries[row.path] = [st.st_ino, st.st_size, st.st_mtime_ns, row.hash]
        else:
            linked += 1
            mtime = (workdir / row.path).lstat().st_mtime_ns
            entries[row.path] = [0, row.size, mtime, row.hash, row.mode]
    other, refused = _place_entries(snapshot.entries, workdir)
    save_state(workdir, started, entries, other)
    marker = workdir / ".pypsa-app" / "state" / "snapshot.json"
    tmp = marker.with_suffix(".tmp")
    tmp.write_text(json.dumps({"version": header.version}))
    tmp.replace(marker)
    return Materialised(linked, copied, fetched, nkept, adopted, refused)
