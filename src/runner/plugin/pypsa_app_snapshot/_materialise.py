"""Rebuild a workdir from a snapshot, linking blobs into a shared tier."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, BinaryIO, Literal

from . import _gitbundle as gitbundle
from ._client import BlobMissing, StoreError
from ._rules import (
    OLD_MTIME_NS,
    beneath_link,
    holds_excluded,
    is_copied,
    is_excluded,
    link_destination,
)
from ._uses import touch_use
from ._walk import (
    STATE_DIR,
    fs_now_ns,
    hash_file,
    link_text,
    load_other,
    load_state,
    save_state,
    tier_object,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from ._client import BlobReader, EntryRow, FileRow, Header, Snapshot, SnapshotStore

_DEFAULT_MODE = 0o644
_LINK_ENTRY = 5
_CHUNK = 1 << 20


@dataclass(frozen=True)
class Materialised:
    linked: int
    copied: int
    fetched: int
    kept: int = 0
    adopted: int = 0
    skipped: int = 0
    refused: tuple[str, ...] = ()


def fetch_blob(store: BlobReader, tier: Path, digest: str, size: int | None) -> None:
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
    optional: set[str],
    paths: dict[str, str],
) -> int:
    """Fetch the blobs the tier lacks.

    A blob in `optional` may be missing from the store, any other miss raises
    `BlobMissing` naming its path.
    """
    missing = {d: n for d, n in blobs.items() if not tier_object(tier, d).exists()}
    done = 0
    if progress:
        progress(0, len(missing))
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        futures = [
            pool.submit(fetch_blob, store, tier, d, n) for d, n in missing.items()
        ]
        for digest, future in zip(missing, futures, strict=True):
            try:
                future.result()
            except (BlobMissing, FileNotFoundError) as exc:
                if digest in optional:
                    continue
                if not isinstance(exc, BlobMissing):
                    raise
                msg = f"blob {digest} for {paths[digest]} is not in the site tier"
                raise BlobMissing(msg) from exc
            done += 1
            if progress:
                progress(done, len(missing))
    return done


def fetch_lazy(
    workdir: Path,
    tier: Path,
    store: SnapshotStore,
    *,
    optional: Callable[[str], bool] | None = None,
    jobs: int = 8,
) -> int:
    """Fetch the missing blobs of the walk state's links into the tier.

    It never touches `workdir`, and returns how many landed. A regular file at a
    link's path holding its bytes joins the tier instead of being fetched. A blob
    the store lacks raises `BlobMissing`, unless every link to it is a path
    `optional` accepts: a retrieved row the cluster never delivered may stay a
    dangling link.
    """
    _written, entries = load_state(workdir)
    links = {
        path: entry
        for path, entry in entries.items()
        if len(entry) == _LINK_ENTRY and not tier_object(tier, entry[3]).exists()
    }
    adopted = 0
    for path, entry in list(links.items()):
        if tier_object(tier, entry[3]).exists():
            del links[path]
        elif _inside(workdir, tier, path) and _adopt_file(
            workdir, path, entry[1], entry[3], tier
        ):
            adopted += 1
            del links[path]
    blobs: dict[str, int | None] = {entry[3]: entry[1] for entry in links.values()}
    paths: dict[str, str] = {}
    for path, entry in links.items():
        if optional is None or not optional(path):
            paths.setdefault(entry[3], path)
    return adopted + _fetch_missing(
        store, tier, blobs, None, jobs, set(blobs) - set(paths), paths
    )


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


def _unlink_parents(workdir: Path, paths: set[str]) -> None:
    """Remove each real or guest link standing where a folder above `paths` belongs."""
    parents = {p for path in paths for p in PurePosixPath(path).parents if p.name}
    # Top down, so no lookup below goes through a link.
    for parent in sorted(parents, key=lambda p: len(p.parts)):
        if link_text(workdir / parent) is not None:
            (workdir / parent).unlink()


def _place(row: FileRow, workdir: Path, tier: Path, *, copy: bool) -> None:
    dest = workdir / row.path
    if dest.is_symlink() or dest.is_file():
        dest.unlink()
    elif dest.is_dir():
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    blob = tier_object(tier, row.hash)
    if blob.exists():
        touch_use(tier, row.hash)
    if copy:
        # Renamed into place, so a copy cut off halfway never reads as an edit.
        tmp = workdir / STATE_DIR / "copy.tmp"
        tmp.unlink(missing_ok=True)
        shutil.copyfile(blob, tmp)
        tmp.chmod(row.mode if row.mode is not None else _DEFAULT_MODE)
        if row.mtime_ns is not None:
            os.utime(tmp, ns=(row.mtime_ns, row.mtime_ns))
        tmp.replace(dest)
        return
    dest.symlink_to(blob.absolute())
    if row.mtime_ns is not None:
        os.utime(dest, ns=(row.mtime_ns, row.mtime_ns), follow_symlinks=False)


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
            and st.st_nlink == 1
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


def _edited_since_walk(
    row: FileRow, workdir: Path, tier: Path, entry: list[Any] | None
) -> bool:
    """Whether the path of `row` holds something the user changed since the walk.

    A path the walk never saw counts as changed when it holds anything but the row's
    bytes, and a walked path counts as changed when its type is no longer the walked
    one or its link names another blob than the walked one or the row's, as an upload
    into the tier does. None of these is overwritten or removed.
    """
    path = workdir / row.path
    try:
        st = path.lstat()
    except OSError:
        return False
    if entry is None:
        return not _holds_row(path, st, row, tier)
    if stat.S_ISREG(st.st_mode):
        return entry[:3] != [st.st_ino, st.st_size, st.st_mtime_ns]
    if len(entry) != _LINK_ENTRY or not stat.S_ISLNK(st.st_mode):
        return True
    return path.readlink().name not in (entry[3], row.hash)


def _written_since_walk(
    path: str, workdir: Path, tier: Path, known: dict[str, list[Any]]
) -> bool:
    """Whether `path`, no file of the snapshot, holds a file newer than the walk.

    A link into the tier is a file, any other link is not.
    """
    leaf = workdir / path
    try:
        st = leaf.lstat()
    except OSError:
        return False
    entry = known.get(path)
    if stat.S_ISREG(st.st_mode):
        return entry is None or entry[:3] != [st.st_ino, st.st_size, st.st_mtime_ns]
    if not stat.S_ISLNK(st.st_mode):
        return False
    digest = leaf.readlink().name
    if Path(os.path.normpath(leaf.absolute().parent / leaf.readlink())) != (
        tier_object(tier, digest).absolute()
    ):
        return False
    return entry is None or entry[3] != digest


def _holds_row(path: Path, st: os.stat_result, row: FileRow, tier: Path) -> bool:
    """Whether `path` is a file with the row's bytes or a link to its tier blob."""
    if stat.S_ISLNK(st.st_mode):
        blob = tier_object(tier, row.hash).absolute()
        return Path(os.path.normpath(path.absolute().parent / path.readlink())) == blob
    return (
        stat.S_ISREG(st.st_mode)
        and st.st_size == row.size
        and hash_file(path) == row.hash
    )


def _edited_paths(
    snapshot: Snapshot, workdir: Path, tier: Path, known: dict[str, list[Any]]
) -> set[str]:
    return {
        row.path
        for row in snapshot.files
        if _edited_since_walk(row, workdir, tier, known.get(row.path))
    }


def _write_marker(workdir: Path, version: int | None) -> None:
    marker = workdir / ".pypsa-app" / "state" / "snapshot.json"
    tmp = marker.with_suffix(".tmp")
    tmp.write_text(json.dumps({"version": version}))
    tmp.replace(marker)


def _adopt(row: FileRow, workdir: Path, tier: Path) -> bool:
    """Copy the on-disk file of `row` into the tier when it holds the row's bytes."""
    return _adopt_file(workdir, row.path, row.size, row.hash, tier)


def _adopt_file(
    workdir: Path, path: str, size: int | None, digest: str, tier: Path
) -> bool:
    """Copy the regular file at `path` into the tier when it holds `digest`.

    The copy is checked, not the source: a writer editing the file meanwhile
    leaves nothing in the tier, and the store fetch decides instead.
    """
    src = workdir / path
    try:
        st = src.lstat()
    except OSError:
        return False
    if not stat.S_ISREG(st.st_mode) or (size is not None and st.st_size != size):
        return False
    dest = tier_object(tier, digest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=dest.parent, prefix=".adopt-")
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as out:
            copied = _copy_source(src, out, size)
        if copied != digest:
            return False
        if dest.exists():
            touch_use(tier, digest)
            return True
        os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
        tmp.chmod(0o444)
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)
    touch_use(tier, digest)
    return True


def _copy_source(src: Path, out: BinaryIO, size: int | None = None) -> str | None:
    """Copy `src` into `out` and return the digest of the bytes copied.

    The open neither blocks nor follows a link, so a FIFO or link swapped in
    after the caller's lstat is refused. Anything but a regular file of
    `size` bytes, or a source that fails to open or read, gives None and the
    store fetch decides; a write error on `out` still raises.
    """
    flags = os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(src, flags)
    except OSError:
        return None
    with os.fdopen(fd, "rb") as inp:
        try:
            st = os.fstat(fd)
        except OSError:
            return None
        if not stat.S_ISREG(st.st_mode) or (size is not None and st.st_size != size):
            return None
        hasher = hashlib.sha256()
        while True:
            try:
                chunk = inp.read(_CHUNK)
            except OSError:
                return None
            if not chunk:
                return hasher.hexdigest()
            hasher.update(chunk)
            out.write(chunk)


def _inside(workdir: Path, tier: Path, resolved: str) -> bool:
    """Whether `resolved` stays under the workdir once its folders and links resolve.

    A final target outside the workdir is accepted only as a non-folder under the
    tier's objects.
    """
    root = Path(os.path.realpath(workdir))
    real = Path(os.path.realpath(workdir / resolved))
    parent = Path(os.path.realpath((workdir / resolved).parent))
    if not parent.is_relative_to(root):
        return False
    if real.is_relative_to(root):
        return True
    return real.is_relative_to(Path(os.path.realpath(tier / "objects"))) and (
        not real.is_dir()
    )


def _parent_is_plain(workdir: Path, path: str) -> bool:
    """Whether no link sits among the folders above `path`."""
    parent = (workdir / path).parent
    expected = Path(os.path.realpath(workdir)) / parent.relative_to(workdir)
    return Path(os.path.realpath(parent)) == expected


def _is_special(path: Path) -> bool:
    """Say whether `path` holds something other than a link, a file or a folder.

    Such a thing, for example a FIFO, is not ours to delete.
    """
    try:
        mode = path.lstat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        return False
    return not (stat.S_ISLNK(mode) or stat.S_ISREG(mode) or stat.S_ISDIR(mode))


def _place_entry(entry: EntryRow, workdir: Path, tier: Path) -> bool:
    """Create the folder or relative link `entry` names, False when it is refused."""
    dest = workdir / entry.path
    # The parent goes first: a file or link above `dest` makes its lstat fail.
    if (
        holds_excluded(entry.path)
        or not _parent_is_plain(workdir, entry.path)
        or _is_special(dest)
    ):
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
    if target is None or resolved is None or not _inside(workdir, tier, resolved):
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
    rows: list[EntryRow], workdir: Path, tier: Path
) -> tuple[dict[str, list[Any]], list[str]]:
    """Place every folder, then every link.

    Return the walk-state rows and the refused paths, sorted.

    A refused entry is retried until a full pass places nothing new, as a later
    entry can make its path placeable.
    """
    other: dict[str, list[Any]] = {}
    pending = sorted(rows, key=lambda e: (e.kind != "dir", e.path))
    while pending:
        refused: list[EntryRow] = []
        for entry in pending:
            if _place_entry(entry, workdir, tier):
                other[entry.path] = (
                    ["dir"] if entry.kind == "dir" else ["link", entry.target]
                )
            else:
                refused.append(entry)
        if len(refused) == len(pending):
            break
        pending = refused
    return other, sorted(e.path for e in pending)


def ensure_bundle(store: SnapshotStore, tier: Path, digest: str) -> int:
    """Make the bundle `digest` present in the tier, recording its use; 1 if fetched."""
    if tier_object(tier, digest).exists():
        touch_use(tier, digest)
        return 0
    fetch_blob(store, tier, digest, None)
    return 1


def _restore_git(
    header: Header, workdir: Path, tier: Path, store: SnapshotStore
) -> int:
    """Restore `.git` from the header's bundle and return how many blobs it fetched.

    The base bundle is taken first when the workdir lacks the commit a thin one
    builds on.
    """
    if not header.bundle_hash:
        return 0
    bundle = tier_object(tier, header.bundle_hash)
    fetched = ensure_bundle(store, tier, header.bundle_hash)
    base = header.base_bundle_hash
    if base and gitbundle.lacks_prerequisites(workdir, bundle):
        fetched += ensure_bundle(store, tier, base)
        gitbundle.restore(
            workdir, tier_object(tier, base), header.origin_url, header.pinned_ref
        )
    gitbundle.restore(workdir, bundle, header.origin_url, header.pinned_ref)
    return fetched


def _place_links(workdir: Path, links: dict[str, str], rows: set[str]) -> None:
    """Create the tracked symlinks the walk leaves out of the snapshot.

    A row, or a file or directory already at the path, wins over the link.
    """
    root = workdir.resolve()
    for path, target in links.items():
        dest = workdir / path
        if path in rows:
            continue
        if dest.is_symlink():
            if str(dest.readlink()) == target:
                continue
            dest.unlink()
        elif dest.exists():
            continue
        parent = dest.parent.resolve()
        if not parent.is_relative_to(root) or is_excluded(
            parent.relative_to(root).as_posix()
        ):
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.symlink_to(target)


def _absent(
    plan: list[tuple[FileRow, bool, bool]],
    blobs: dict[str, int | None],
    tier: Path,
    lazy: Callable[[FileRow], bool] | None,
) -> set[str]:
    """Return the paths whose blob was optional, not fetched and not placed dangling."""
    return {
        row.path
        for row, copy, kept in plan
        if not (kept and copy)
        and row.hash in blobs
        and not tier_object(tier, row.hash).exists()
        and not (not copy and lazy is not None and lazy(row))
    }


def _place_plan(
    plan: list[tuple[FileRow, bool, bool]],
    known: dict[str, list[Any]],
    edited: set[str],
    workdir: Path,
    tier: Path,
) -> tuple[int, int, int, dict[str, list[Any]]]:
    """Place the rows that are not kept.

    Returns the linked, copied and kept counts and the walk state entries.
    """
    linked = copied = nkept = 0
    entries: dict[str, list[Any]] = {p: known[p] for p in edited if p in known}
    for row, copy, kept in plan:
        if kept:
            nkept += 1
            entries[row.path] = known[row.path]
            continue
        _place(row, workdir, tier, copy=copy)
        if copy:
            copied += 1
            st = (workdir / row.path).stat()
            entries[row.path] = [st.st_ino, st.st_size, st.st_mtime_ns, row.hash]
        else:
            linked += 1
            mtime = (workdir / row.path).lstat().st_mtime_ns
            entries[row.path] = [0, row.size, mtime, row.hash, row.mode]
    return linked, copied, nkept, entries


@dataclass(frozen=True)
class _RowPlan:
    """How to place each row, and the blobs the tier lacks for that."""

    rows: list[tuple[FileRow, bool, bool]]  # (row, copy, kept)
    blobs: dict[str, int | None]
    # A path of each blob that must not be missing from the store.
    required: dict[str, str]
    adopted: int

    def fetch(
        self,
        store: SnapshotStore,
        tier: Path,
        progress: Callable[[int, int], None] | None,
        jobs: int,
    ) -> int:
        optional = self.blobs.keys() - self.required.keys()
        return _fetch_missing(
            store, tier, self.blobs, progress, jobs, optional, self.required
        )


def _plan_rows(
    snapshot: Snapshot,
    workdir: Path,
    tier: Path,
    edited: set[str],
    *,
    lazy: Callable[[FileRow], bool] | None,
    copy_if: Callable[[FileRow], bool] | None,
    optional: Callable[[FileRow], bool] | None,
) -> _RowPlan:
    """Plan every row outside `edited`, adopting files on disk into the tier."""
    written_ns, known = load_state(workdir)
    tracked = {r.path for r in snapshot.files if r.tracked}
    rows: list[tuple[FileRow, bool, bool]] = []
    blobs: dict[str, int | None] = {}
    required: dict[str, str] = {}
    adopted = 0
    for row in snapshot.files:
        if row.path in edited:
            continue
        copy = (
            is_copied(row.path, tracked)
            or bool((row.mode or 0) & 0o111)
            or (copy_if is not None and copy_if(row))
        )
        kept = _is_kept(row, known.get(row.path), workdir, tier, written_ns, copy=copy)
        rows.append((row, copy, kept))
        if kept and copy:
            continue
        if tier_object(tier, row.hash).exists():
            continue
        if not kept and _adopt(row, workdir, tier):
            adopted += 1
        elif not (not copy and lazy is not None and lazy(row)):
            blobs[row.hash] = row.size
            if optional is None or not optional(row):
                required.setdefault(row.hash, row.path)
    return _RowPlan(rows, blobs, required, adopted)


def prefetch(  # noqa: PLR0913 the options of `materialise`
    snapshot: Snapshot,
    workdir: Path,
    tier: Path,
    store: SnapshotStore,
    *,
    progress: Callable[[int, int], None] | None = None,
    jobs: int = 8,
    lazy: Callable[[FileRow], bool] | None = None,
    copy_if: Callable[[FileRow], bool] | None = None,
    optional: Callable[[FileRow], bool] | None = None,
    keep_local: bool = False,
) -> int:
    """Fetch what `materialise` with the same options needs, and count it.

    Only the tier is written, so a caller can do this ahead of the lock under which
    it changes `workdir`.
    """
    fetched = 0
    header = snapshot.header
    if header.bundle_hash:
        fetched += ensure_bundle(store, tier, header.bundle_hash)
        bundle = tier_object(tier, header.bundle_hash)
        if header.base_bundle_hash and (
            not workdir.is_dir() or gitbundle.lacks_prerequisites(workdir, bundle)
        ):
            fetched += ensure_bundle(store, tier, header.base_bundle_hash)
    _written, known = load_state(workdir)
    edited = _edited_paths(snapshot, workdir, tier, known) if keep_local else set()
    plan = _plan_rows(
        snapshot,
        workdir,
        tier,
        edited,
        lazy=lazy,
        copy_if=copy_if,
        optional=optional,
    )
    return fetched + plan.fetch(store, tier, progress, jobs)


def materialise(  # noqa: PLR0913
    snapshot: Snapshot,
    workdir: Path,
    tier: Path,
    store: SnapshotStore,
    *,
    progress: Callable[[int, int], None] | None = None,
    jobs: int = 8,
    lazy: Callable[[FileRow], bool] | None = None,
    copy_if: Callable[[FileRow], bool] | None = None,
    optional: Callable[[FileRow], bool] | None = None,
    prune: Literal["all", "known", "none"] = "all",
    keep_local: bool = False,
) -> Materialised:
    """Make `workdir` hold the snapshot's files and tracked links.

    Only the rows that differ are touched. A placed row stays, a file on disk with the
    row's bytes joins the tier instead of being fetched, a linked row `lazy` selects is
    placed dangling, and a tracked row or one `copy_if` selects is a copy instead of a
    link. A row `optional` selects whose blob the store lacks is left absent. `prune`
    is `all` for every path outside the snapshot, `known` for those the walk state
    knows, `none` for no path. Unless `none`, a link above a snapshot path goes too, so
    nothing is placed through it. `keep_local` leaves a path edited since the last walk,
    or one the walk never saw that holds other bytes, in place and counts it as skipped.
    A file written since at the path of a link or folder of the snapshot, or at one it
    no longer has, stays too, and what the snapshot has below it is left out.
    """
    workdir.mkdir(parents=True, exist_ok=True)
    started = fs_now_ns(workdir)
    _written_ns, known = load_state(workdir)
    header = snapshot.header
    links = header.tracked_links
    snapshot_entries = snapshot.entries
    fetched = _restore_git(header, workdir, tier, store)
    if prune != "none":
        # The walk skips a link that leaves the project, so the prune may not know it.
        _unlink_parents(workdir, {r.path for r in (*snapshot.files, *snapshot.entries)})

    edited: set[str] = set()
    stale = set(known) | set(load_other(workdir))
    if keep_local:
        edited = _edited_paths(snapshot, workdir, tier, known)
        rows = {f.path for f in snapshot.files}
        placed = rows | set(links) | {e.path for e in snapshot.entries}
        folders = {str(p) for path in placed for p in PurePosixPath(path).parents}
        candidates = stale | placed | folders
        written = {
            path
            for path in candidates - rows
            if _written_since_walk(path, workdir, tier, known)
        }
        stale -= written

        def fits(path: str) -> bool:
            return path not in written and not beneath_link(path, written)

        links = {path: target for path, target in links.items() if fits(path)}
        snapshot_entries = [e for e in snapshot.entries if fits(e.path)]
        snapshot = replace(snapshot, files=[f for f in snapshot.files if fits(f.path)])
    row_plan = _plan_rows(
        snapshot,
        workdir,
        tier,
        edited,
        lazy=lazy,
        copy_if=copy_if,
        optional=optional,
    )
    fetched += row_plan.fetch(store, tier, progress, jobs)

    absent = _absent(row_plan.rows, row_plan.blobs, tier, lazy)
    plan = [p for p in row_plan.rows if p[0].path not in absent]
    entry_paths = {e.path for e in snapshot_entries}
    if prune != "none":
        _remove_stale(
            workdir,
            ({f.path for f in snapshot.files} - absent) | entry_paths | set(links),
            None if prune == "all" else stale,
        )
    linked, copied, nkept, entries = _place_plan(plan, known, edited, workdir, tier)
    other, refused = _place_entries(snapshot_entries, workdir, tier)
    _place_links(workdir, links, {f.path for f in snapshot.files} | entry_paths)
    save_state(workdir, started, entries, other)
    if not refused:
        _write_marker(workdir, header.version)
    return Materialised(
        linked,
        copied,
        fetched,
        nkept,
        row_plan.adopted,
        skipped=len(edited),
        refused=tuple(refused),
    )
