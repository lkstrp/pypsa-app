"""What a project folder holds, what to move of it and which changes of a run to keep.

The user's edits and deletions win over a run.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import posixpath
import shutil
import stat
from base64 import urlsafe_b64decode
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, BinaryIO, Literal

from runner.plugin.pypsa_app_snapshot import (
    NOT_THERE,
    beneath_link,
    hash_open,
    is_excluded,
    left_out,
    link_destination,
    matches_any,
    open_parent,
    open_regular,
    path_problem,
    raw_link_target,
    walk_live,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

# One path component, as GNU rsync makes no parents for a partial dir.
PARTIAL_DIR = ".pypsa-app-partial"

# Folders whose remote content outlives its local absence.
_REMOTE_OWNED = frozenset({".snakemake", ".pypsa-app"})

# Where Snakemake marks each output it has not finished, to make it again.
_INCOMPLETE_MARKERS = ".snakemake/incomplete/"


@dataclass(frozen=True)
class Item:
    """A local file or in-project link."""

    path: str
    kind: Literal["file", "link"]
    digest: str | None
    target: str | None
    mode: int
    mtime_ns: int
    # The store object a store link points at.
    source: str | None
    # A local link's text as it stood on disk, where `target` is what it resolves to.
    raw: str | None = None


@dataclass(frozen=True)
class RemoteItem:
    """A cluster file or link, its stat fields as `find` printed them."""

    path: str
    kind: str
    size: str
    mtime: str
    ctime: str
    inode: str
    target: str | None
    # A link that leads nowhere, as one into the cluster's store does after a sweep.
    dangling: bool = False


@dataclass(frozen=True)
class Rules:
    """The patterns of the paths a transfer treats differently."""

    exclude: tuple[str, ...]
    retrieved: tuple[str, ...]
    keep: tuple[str, ...]


@dataclass(frozen=True)
class Sent:
    """What was sent for a run, and how the cluster listed it then."""

    items: dict[str, Item]
    remote: dict[str, RemoteItem]
    rules: Rules

    @classmethod
    def from_dict(cls, saved: dict[str, Any]) -> Sent:
        """Read back what `dataclasses.asdict` made of a `Sent`."""
        return cls(
            {p: Item(**row) for p, row in saved["items"].items()},
            {p: RemoteItem(**row) for p, row in saved["remote"].items()},
            Rules(**{k: tuple(v) for k, v in saved["rules"].items()}),
        )


def _bare(patterns: Sequence[str]) -> list[str]:
    """Return patterns that may be written root-anchored or as folders without that."""
    return [p.strip("/") for p in patterns]


def _matches(path: str, patterns: Sequence[str]) -> bool:
    return matches_any(path, _bare(patterns))


def _in_partial_dir(path: str) -> bool:
    return PARTIAL_DIR in path.split("/")


def _excluded(path: str, rules: Rules) -> bool:
    # The app's own folder, `project.json` above all, is never a run's to change.
    if path.casefold().split("/", 1)[0] == ".pypsa-app":
        return True
    if is_excluded(path) or _in_partial_dir(path):
        return True
    return left_out(path, _bare(rules.exclude))


def _abandoned(path: str, items: dict[str, Item]) -> bool:
    """Whether `path` is the partial copy of a file that is not sent any more."""
    *folders, name = path.split("/")
    if folders[-1:] != [PARTIAL_DIR]:
        return False
    return "/".join([*folders[:-1], name]) not in items


def scan(
    workdir: Path, tier: Path | None, rules: Rules
) -> tuple[dict[str, Item], set[str], set[str]]:
    """Return the files and links of `workdir`, the paths skipped and the empty folders.

    A store link into `tier` counts as the file it stands for.
    """
    walked = walk_live(
        workdir,
        # Nothing exists below the null device, so no link counts as a store link.
        tier or Path(os.devnull),
        skip=lambda path: _excluded(path.removesuffix("/"), rules),
    )
    items = {
        row.path: Item(
            row.path,
            "file",
            row.hash,
            None,
            row.mode,
            row.mtime_ns,
            None if row.source == workdir / row.path else str(row.source),
        )
        for row in walked.files
    }
    for entry in walked.entries:
        if entry.kind == "link":
            assert entry.mtime_ns is not None  # noqa: S101 a walked link has its time
            items[entry.path] = Item(
                entry.path,
                "link",
                None,
                entry.target,
                0o777,
                entry.mtime_ns,
                None,
                _raw_text(workdir / entry.path, entry.mtime_ns),
            )
    # Entered for a run's files, an excluded folder may only look empty.
    empty = {
        entry.path
        for entry in walked.entries
        if entry.kind == "dir" and not _matches(entry.path, rules.exclude)
    }
    return items, {s.path for s in walked.skipped}, empty


def _raw_text(link: Path, walked_ns: int) -> str | None:
    """Return the text of `link`, None when it is no longer the one walked."""
    try:
        text = raw_link_target(link)
        return text if link.lstat().st_mtime_ns == walked_ns else None
    except OSError as exc:
        if exc.errno not in NOT_THERE:
            raise
        return None


# Per path the digest or link target, the mode and the remote entry.
MirrorState = dict[str, tuple[str | None, int, RemoteItem]]


def content_of(item: Item) -> tuple[str | None, int]:
    """Return the digest or link target of `item`, and its mode."""
    return (item.digest if item.kind == "file" else item.target, item.mode)


def to_send(
    items: dict[str, Item],
    mirror_state: MirrorState,
    remote: dict[str, RemoteItem],
) -> set[str]:
    """Return the paths the cluster does not hold as they are here.

    `mirror_state` records per path what was last put there, and the remote entry
    it made.
    """
    return {
        path
        for path, item in items.items()
        if mirror_state.get(path) != (*content_of(item), remote.get(path))
    }


def to_delete(
    items: dict[str, Item],
    skipped: set[str],
    remote: dict[str, RemoteItem],
    rules: Rules,
) -> set[str]:
    """Return the remote paths to remove because they are absent here."""
    here = {str(p) for path in items for p in (path, *PurePosixPath(path).parents)}

    def finished_here(path: str) -> bool:
        output = _unfinished_output(path)
        # Of a kept or retrieved output the mirror may still hold unfinished files.
        if output is None or output not in here:
            return False
        return not _matches(output, (*rules.retrieved, *rules.keep))

    return {
        path
        for path in remote
        if _abandoned(path, items)
        or (
            path not in items
            and path not in skipped
            and not beneath_link(path, skipped)
            and (not _REMOTE_OWNED.intersection(path.split("/")) or finished_here(path))
            and not _excluded(path, rules)
            and not _matches(path, rules.retrieved)
            and not _matches(path, rules.keep)
        )
    }


def changed_by_run(sent: Sent, remote: dict[str, RemoteItem]) -> dict[str, RemoteItem]:
    """Return the entries of `remote` the run made or changed, of those to fetch."""
    return {
        path: entry
        for path, entry in remote.items()
        if sent.remote.get(path) != entry
        and not _excluded(path, sent.rules)
        and not _matches(path, sent.rules.retrieved)
    }


def _unfinished_output(marker: str) -> str | None:
    """Return the output that `marker` names, None when it is no marker."""
    if not marker.startswith(_INCOMPLETE_MARKERS):
        return None
    # Snakemake splits a long name into folders that start with an `@`.
    parts = marker.removeprefix(_INCOMPLETE_MARKERS).split("/")
    try:
        name = urlsafe_b64decode("".join(p.removeprefix("@") for p in parts)).decode()
    except ValueError:
        return None
    return posixpath.normpath(name)


def cleared_markers(sent: Sent, remote: dict[str, RemoteItem]) -> dict[str, str]:
    """Map each sent marker that the run cleared to the output it names."""
    return {
        path: output
        for path in sent.items
        if path in sent.remote
        and path not in remote
        and (output := _unfinished_output(path)) is not None
    }


def cleared_by_run(
    sent: Sent, remote: dict[str, RemoteItem], cleared: dict[str, str]
) -> list[str]:
    """Return what to remove here for the `cleared` markers, in that order.

    Unfinished files go before their marker, as without it they count as finished.
    """
    outputs = set(cleared.values())
    there = {str(p) for path in remote for p in PurePosixPath(path).parents}
    files, folders = [], set()
    for path in sent.items:
        parents = [str(p) for p in PurePosixPath(path).parents]
        at = next((i for i, p in enumerate([path, *parents]) if p in outputs), None)
        if at is not None and path in sent.remote and path not in remote:
            files.append(path)
            folders.update(p for p in parents[:at] if p not in there)
    # Deepest first, as an empty folder would count as a finished output.
    return [*files, *sorted(folders, reverse=True), *cleared]


def _same(a: Item | None, b: Item | None) -> bool:
    if a is None or b is None:
        return False
    return (a.kind, a.digest, a.target) == (b.kind, b.digest, b.target)


def decide(
    base: Item | None, local: Item | None, run: Item
) -> Literal["write", "same", "keep_local"]:
    """Say what to do with the run's version of a path, `base` being what was sent."""
    if _same(run, base):
        return "same"
    untouched = _same(local, base) or (local is None and base is None)
    return "write" if untouched or _same(local, run) else "keep_local"


# What stands at a local path that is neither a file nor a link, equal to nothing.
_OTHER = Item("", "file", None, None, 0, 0, None)


def _signature(st: os.stat_result) -> tuple[int, ...]:
    return (st.st_mode, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _stat(folder: int, name: str) -> tuple[int, ...] | None:
    try:
        return _signature(os.stat(name, dir_fd=folder, follow_symlinks=False))
    except FileNotFoundError:
        return None


def _read(
    workdir: Path, path: str, base: Item | None
) -> tuple[Item | None, tuple[int, ...] | None]:
    """Return what stands at `workdir/path` and its stat from before it was read."""
    with open_parent(workdir, path) as (folder, name):
        try:
            st = os.stat(name, dir_fd=folder, follow_symlinks=False)
        except FileNotFoundError:
            return None, None
        target = raw_link_target(name, st, dir_fd=folder)
        if target is not None:
            # An untouched link or store link still stands for what was sent.
            linked = os.path.normpath((workdir / path).absolute().parent / target)
            if base is not None and (base.raw == target or base.source == linked):
                return base, _signature(st)
            item = Item(path, "link", None, target, 0o777, st.st_mtime_ns, None)
        elif stat.S_ISREG(st.st_mode):
            with open_regular(name, dir_fd=folder) as file:
                digest = hash_open(file)
            item = Item(path, "file", digest, None, 0, st.st_mtime_ns, None)
        else:
            item = _OTHER
        return item, _signature(st)


def apply_one(
    workdir: Path, staged: Path | None, run: Item, base: Item | None
) -> Literal["applied", "not_applied", "unchanged"]:
    """Put the run's version of one path into `workdir`, unless the local one wins.

    `staged` holds the bytes of a file and stays where it is. A missing `workdir`
    raises `FileNotFoundError`.
    """
    workdir.stat()
    if path_problem(run.path, stored=False) or (
        run.kind == "link" and link_destination(run.path, run.target or "") is None
    ):
        return "not_applied"
    try:
        local, seen = _read(workdir, run.path, base)
    except OSError as exc:
        if exc.errno not in NOT_THERE:
            raise
        # A missing folder, or a file or link in the way, is caught by the mkdir later.
        local, seen = None, None
    verdict = decide(base, local, run)
    if verdict != "write":
        return "unchanged" if verdict == "same" else "not_applied"
    if _same(local, run):
        return "applied"
    # Opened here, so a lost staged file raises and is not taken for a conflict.
    if run.kind == "file":
        assert staged is not None  # noqa: S101 a fetched file is staged
        opened = open_regular(staged)
    else:
        opened = contextlib.nullcontext()
    with opened as source:
        try:
            with open_parent(workdir, run.path, create=True) as (folder, name):
                written = _write(folder, name, staged, source, run, seen)
        except OSError as exc:
            if exc.errno not in NOT_THERE:
                raise
            return "not_applied"
    return "applied" if written else "not_applied"


def remove_cleared(workdir: Path, path: str, sent: Item | None) -> None:
    """Remove `path`, unless it was written since it was sent.

    Without `sent` it is a folder, which goes only when empty.
    """
    try:
        if sent is None:
            with (
                open_parent(workdir, path) as (folder, name),
                contextlib.suppress(OSError),
            ):
                os.rmdir(name, dir_fd=folder)
            return
        local, _ = _read(workdir, path, sent)
        if _same(local, sent) and local and local.mtime_ns == sent.mtime_ns:
            with open_parent(workdir, path) as (folder, name):
                os.unlink(name, dir_fd=folder)
    except OSError as exc:
        if exc.errno not in NOT_THERE:
            raise


def _write(
    folder: int,
    name: str,
    staged: Path | None,
    source: BinaryIO | None,
    run: Item,
    seen: tuple[int, ...] | None,
) -> bool:
    """Put `run` at `name`, False when `name` no longer has the stat `seen`."""
    if _stat(folder, name) != seen:
        return False
    # The same for each attempt, so a retry removes what a killed one left.
    tmp = f".pypsa-app-apply-{hashlib.sha256(os.fsencode(name)).hexdigest()[:16]}"
    try:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp, dir_fd=folder)
        if run.kind == "link":
            assert run.target is not None  # noqa: S101 a link has a target
            os.symlink(run.target, tmp, dir_fd=folder)
            times = (run.mtime_ns, run.mtime_ns)
            os.utime(tmp, ns=times, dir_fd=folder, follow_symlinks=False)
        else:
            assert staged is not None  # noqa: S101 a fetched file is staged
            assert source is not None  # noqa: S101 `apply_one` opened it
            _place(folder, tmp, staged, source.fileno(), run)
            # Last before the path changes, as a stamped file counts as written.
            _stamp(source.fileno(), run)
        return _put(folder, tmp, name, seen)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp, dir_fd=folder)


def _put(folder: int, tmp: str, name: str, seen: tuple[int, ...] | None) -> bool:
    """Move the complete `tmp` to `name`, False when `name` changed since `seen`."""
    if seen is None:
        # A link refuses to replace what appeared since, where a rename would not.
        try:
            os.link(
                tmp, name, src_dir_fd=folder, dst_dir_fd=folder, follow_symlinks=False
            )
        except FileExistsError:
            return False
        except OSError:
            # No hard links here.
            pass
        else:
            return True
    if _stat(folder, name) != seen:
        return False
    os.replace(tmp, name, src_dir_fd=folder, dst_dir_fd=folder)
    return True


def _place(folder: int, tmp: str, staged: Path, source: int, run: Item) -> None:
    """Create `tmp` with the bytes of `staged`, whose time stays as it is."""
    try:
        os.link(staged, tmp, dst_dir_fd=folder, follow_symlinks=False)
    except OSError:
        _copy(folder, tmp, source, run)


def _copy(folder: int, tmp: str, source: int, run: Item) -> None:
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=folder)
    try:
        with (
            os.fdopen(source, "rb", closefd=False) as read,
            os.fdopen(fd, "wb", closefd=False) as written,
        ):
            shutil.copyfileobj(read, written)
        _stamp(fd, run)
    finally:
        os.close(fd)


def _stamp(fd: int, run: Item) -> None:
    os.fchmod(fd, run.mode & 0o777)
    os.utime(fd, ns=(run.mtime_ns, run.mtime_ns))
