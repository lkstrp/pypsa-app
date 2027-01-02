"""List a workdir as snapshot rows, rehashing only what changed since the last walk."""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import secrets
import stat
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO, Literal

from ._client import EntryRow, FileRow
from ._guest_stat import MAX_TARGET_BYTES, guest_symlink_target, raw_link_target
from ._nofollow import NOT_THERE, open_parent, open_regular
from ._rules import (
    MAX_LINK_CHARS,
    climbs_after_name,
    fits_store,
    holds_excluded,
    is_excluded,
    is_hash,
    left_out,
    link_destination,
    matches_any,
    path_problem,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    # Called with the open file and its path in the workdir.
    Hasher = Callable[[BinaryIO, str], str]

log = logging.getLogger(__name__)

STATE_DIR = Path(".pypsa-app") / "state"
WALK_STATE = STATE_DIR / "walk.json"
_LIVE_STATE = f"{STATE_DIR}/inputs.json"
_OPEN_DIR = os.O_RDONLY | os.O_DIRECTORY
_CHUNK = 1 << 20
# The mode a link into the tier reports: the blob is shared, so it carries none.
LINK_MODE = 0o644
# Inode, size, mtime and digest, to which a tier link's entry adds the mode.
_FILE_ENTRY = 4
_LINK_ENTRY = 5
# The kernel's own limit on links followed in one lookup.
_MAX_HOPS = 40
# Each level of a live walk takes stack frames and a descriptor, and a guest can nest
# folders without end.
_MAX_LIVE_PARTS = 128


@dataclass(frozen=True)
class Walked(FileRow):
    """A row with the file its bytes are read from."""

    mtime_ns: int
    mode: int
    source: Path = field(kw_only=True)


@dataclass(frozen=True)
class Skipped:
    """A path the snapshot cannot hold, with why."""

    path: str
    reason: Literal["outside_root", "dangling", "special", "invalid"]


@dataclass(frozen=True)
class WalkResult:
    files: list[Walked]
    entries: list[EntryRow]
    skipped: list[Skipped]


def hash_open(file: BinaryIO) -> str:
    h = hashlib.sha256()
    while chunk := file.read(_CHUNK):
        h.update(chunk)
    return h.hexdigest()


def hash_file(path: Path) -> str:
    with path.open("rb") as f:
        return hash_open(f)


def _hash_walked(file: BinaryIO, _rel: str) -> str:
    return hash_open(file)


def tier_object(tier: Path, digest: str) -> Path:
    """Return the tier path of a blob, `ValueError` for a malformed digest."""
    if not is_hash(digest):
        msg = f"not a sha256 digest: {digest!r}"
        raise ValueError(msg)
    return tier / "objects" / digest[:2] / digest


def _well_formed(entries: Any) -> dict[str, list[Any]]:
    """Return the entries holding a real digest, since a run may write the state."""
    return {
        path: entry
        for path, entry in dict(entries).items()
        if isinstance(entry, list)
        and len(entry) >= _FILE_ENTRY
        and is_hash(entry[_FILE_ENTRY - 1])
    }


def load_state(workdir: Path) -> tuple[int, dict[str, list[Any]]]:
    """Load the saved `(written_ns, entries)`, empty when absent or unreadable.

    An entry with a malformed digest is left out.
    """
    try:
        state = json.loads((workdir / WALK_STATE).read_text())
        return int(state["written_ns"]), _well_formed(state["entries"])
    except (OSError, ValueError, KeyError, TypeError):
        return 0, {}


def load_other(workdir: Path) -> dict[str, list[Any]]:
    """Load the saved folder and link rows, `{path: ["dir"] | ["link", target]}`.

    The result is empty when absent or unreadable.
    """
    try:
        return dict(json.loads((workdir / WALK_STATE).read_text())["other"])
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def save_state(
    workdir: Path,
    written_ns: int,
    entries: dict[str, list[Any]],
    other: dict[str, list[Any]] | None = None,
) -> None:
    path = workdir / WALK_STATE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    state = {"written_ns": written_ns, "entries": entries, "other": other or {}}
    tmp.write_text(json.dumps(state))
    tmp.replace(path)


def fs_now_ns(workdir: Path) -> int:
    """Return the filesystem's clock, the mtime of a file written just now.

    The racy cutoff needs its granularity.
    """
    state = workdir / STATE_DIR
    state.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=state, prefix=".clock-")
    os.close(fd)
    try:
        return Path(name).stat().st_mtime_ns
    finally:
        Path(name).unlink(missing_ok=True)


def tier_digest(target: Path, objects: Path) -> str | None:
    """Return the hash a target `<tier>/objects/<aa>/<hash>` names, else None."""
    name = target.name
    if target.parent.parent != objects or target.parent.name != name[:2]:
        return None
    return name if is_hash(name) else None


def walk(
    workdir: Path,
    tier: Path,
    *,
    hasher: Hasher = _hash_walked,
    exclude: Sequence[str] = (),
) -> WalkResult:
    """Walk every file, empty folder and in-project link of `workdir`.

    Only those outside the excludes count. The result is sorted by path, rehashing only
    what changed since the saved state. What the snapshot cannot hold is listed as
    skipped.
    """
    started = fs_now_ns(workdir)
    entries: dict[str, list[Any]] = {}
    result = _scan_tree(
        workdir,
        tier,
        entries=entries,
        caches=[load_state(workdir)],
        hasher=hasher,
        skip=lambda _entry, rel: left_out(rel, exclude),
    )
    # Entered for the run files, a folder is not empty when all else in it is excluded.
    entries_kept = [
        e for e in result.entries if e.kind != "dir" or not matches_any(e.path, exclude)
    ]
    result = replace(result, entries=entries_kept)
    save_state(
        workdir,
        started,
        entries,
        {
            e.path: ["dir"] if e.kind == "dir" else ["link", e.target]
            for e in result.entries
        },
    )
    return result


def walk_live(
    workdir: Path,
    tier: Path,
    *,
    skip: Callable[[str], bool],
    hasher: Hasher = _hash_walked,
) -> WalkResult:
    """Walk `workdir` as `walk` does, while other processes may be writing in it.

    `skip` is asked about each path before it is read or entered, a folder or a
    link to one with a trailing slash. What vanishes during the scan is left out.
    The store's limits on a path and a link target do not apply, but a path of over
    `_MAX_LIVE_PARTS` parts is skipped as invalid.
    The walk state stays as it is, hashes are kept in a cache of its own, also those
    of existing paths this walk skips and another may not. A walk that `hasher` stops by
    raising keeps its hashes too, so the next one goes on there.
    """
    started = _live_clock(workdir)
    live = _load_live(workdir)
    entries: dict[str, list[Any]] = {}
    try:
        return _scan_tree(
            workdir,
            tier,
            entries=entries,
            caches=[load_state(workdir), live],
            hasher=hasher,
            skip=lambda entry, rel: skip(f"{rel}/" if _is_folder(entry) else rel),
            live=True,
        )
    finally:
        if started is not None:
            written_ns, saved = live
            # What was too recent for the old clock must not pass under the new one.
            kept = {
                rel: row
                for rel, row in saved.items()
                if row[2] < written_ns and os.path.lexists(workdir / rel)
            }
            _save_live(workdir, started, {**kept, **entries})


def _live_clock(workdir: Path) -> int | None:
    """`fs_now_ns` following no symlink, None when no cache can be kept."""
    clock = f"{STATE_DIR}/.clock-{secrets.token_hex(8)}"
    try:
        with open_parent(workdir, clock, create=True) as (state, name):
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, dir_fd=state)
            try:
                return os.fstat(fd).st_mtime_ns
            finally:
                os.close(fd)
                os.unlink(name, dir_fd=state)
    except OSError:
        log.warning("no hash cache in %s", workdir, exc_info=True)
        return None


def _load_live(workdir: Path) -> tuple[int, dict[str, list[Any]]]:
    try:
        with (
            open_parent(workdir, _LIVE_STATE) as (state, name),
            open_regular(name, dir_fd=state) as f,
        ):
            saved = json.load(f)
        return int(saved["written_ns"]), _well_formed(saved["entries"])
    except (OSError, ValueError, KeyError, TypeError):
        return 0, {}


def _save_live(workdir: Path, written_ns: int, entries: dict[str, list[Any]]) -> None:
    tmp = f".inputs-{secrets.token_hex(8)}"
    try:
        with open_parent(workdir, _LIVE_STATE, create=True) as (state, name):
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, dir_fd=state)
            try:
                with os.fdopen(fd, "w") as f:
                    json.dump({"written_ns": written_ns, "entries": entries}, f)
                os.replace(tmp, name, src_dir_fd=state, dst_dir_fd=state)
            finally:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(tmp, dir_fd=state)
    except OSError:
        log.warning("hash cache of %s not saved", workdir, exc_info=True)


def _is_folder(entry: os.DirEntry[str]) -> bool:
    """Whether `entry` is a folder or a link to one that can be reached."""
    try:
        return entry.is_dir()
    except OSError:
        return False


def _scan_tree(  # noqa: PLR0915 its closures share the lists
    workdir: Path,
    tier: Path,
    *,
    entries: dict[str, list[Any]],
    caches: Sequence[tuple[int, dict[str, list[Any]]]],
    hasher: Hasher,
    skip: Callable[[os.DirEntry[str], str], bool],
    live: bool = False,
) -> WalkResult:
    """Scan `workdir` into a result, adding the state of its files to `entries`.

    Each cache is a saved `(written_ns, entries)`. With `live`, a path that is gone
    by the time it is read is left out instead of raising, and the store's limits on
    a path and a link target do not apply. Each entry is read relative to the
    descriptor of its folder, so a folder swapped for a link during the scan leads
    nowhere else.
    """
    objects = Path(os.path.normpath(tier.absolute() / "objects"))
    root = os.path.realpath(workdir)
    saved = load_other(workdir)
    rows: list[Walked] = []
    other: list[EntryRow] = []
    skipped: list[Skipped] = []
    # Dropped at the end, as each still makes its parent a folder with content.
    leftovers: set[str] = set()

    def scan(folder: int, prefix: str) -> bool:
        """Whether the folder yielded a file row or an entry."""
        before = len(rows) + len(other)
        with os.scandir(folder) as it:
            children = sorted(it, key=lambda e: e.name)
        for entry in children:
            rel = f"{prefix}{entry.name}"
            if is_excluded(rel) or skip(entry, rel):
                continue
            try:
                visit(folder, entry, rel)
            except OSError as exc:
                if live and exc.errno in NOT_THERE:
                    log.debug("%s vanished during the scan", rel)
                    continue
                # A call relative to `folder` names the entry alone.
                if exc.filename == entry.name:
                    exc.filename = str(workdir / rel)
                raise
        return len(rows) + len(other) > before

    def visit(folder: int, entry: os.DirEntry[str], rel: str) -> None:
        st = entry.stat(follow_symlinks=False)
        raw_target = raw_link_target(entry.name, st, dir_fd=folder)
        too_deep = live and rel.count("/") >= _MAX_LIVE_PARTS
        if too_deep or path_problem(rel, stored=not live) == "invalid":
            skipped.append(Skipped(rel, "invalid"))
        elif raw_target is not None:
            _scan_link(raw_target, rel, st.st_mtime_ns)
        elif entry.is_dir(follow_symlinks=False):
            child = os.open(entry.name, _OPEN_DIR | os.O_NOFOLLOW, dir_fd=folder)
            try:
                if not scan(child, f"{rel}/") and not holds_excluded(rel):
                    other.append(_dir_row(entry, rel))
                    # A prune keeps a nested `.git`, so its folder gets a row only
                    # where the snapshot placed it.
                    if rel not in saved and _holds_git(child):
                        leftovers.add(rel)
            finally:
                os.close(child)
        elif entry.is_file(follow_symlinks=False):
            row, state = _file_row(folder, entry, rel, workdir / rel, caches, hasher)
            rows.append(row)
            entries[rel] = state
        else:
            skipped.append(Skipped(rel, "special"))

    def _scan_link(raw_target: str, rel: str, mtime_ns: int) -> None:
        # A restore would replace the folder holding an excluded path, so the hub
        # refuses any row there.
        if holds_excluded(rel):
            skipped.append(Skipped(rel, "outside_root"))
            return
        target = _lexical_target(workdir / rel, raw_target)
        digest = tier_digest(target, objects)
        if digest is not None:
            matching = (c[rel] for _, c in caches if c.get(rel, [])[3:4] == [digest])
            known = next(matching, None)
            row = _link_row(target, digest, rel, known, mtime_ns)
            if row is None:
                skipped.append(Skipped(rel, "dangling"))
                return
            rows.append(row)
            entries[rel] = [0, row.size, row.mtime_ns, row.hash, row.mode]
            return
        outcome = _link_outcome(workdir / rel, raw_target, rel, root, objects, mtime_ns)
        if (
            not live
            and isinstance(outcome, EntryRow)
            and not fits_store(outcome.target or "", MAX_LINK_CHARS)
        ):
            skipped.append(Skipped(rel, "invalid"))
        elif isinstance(outcome, Skipped):
            skipped.append(outcome)
        else:
            other.append(outcome)

    top = os.open(workdir, _OPEN_DIR)
    try:
        scan(top, "")
    finally:
        os.close(top)
    other = [e for e in other if e.path not in leftovers]
    return WalkResult(rows, sorted(other, key=lambda e: e.path), skipped)


def _holds_git(folder: int) -> bool:
    return any(name.casefold() == ".git" for name in os.listdir(folder))


def _dir_row(entry: os.DirEntry[str], rel: str) -> EntryRow:
    st = entry.stat(follow_symlinks=False)
    return EntryRow(rel, "dir", None, st.st_mtime_ns, stat.S_IMODE(st.st_mode) & 0o777)


def _lexical_target(link: Path, raw_target: str) -> Path:
    return Path(os.path.normpath(link.absolute().parent / raw_target))


def _under(path: str, root: str) -> str | None:
    """`path` relative to `root`, None when it is not below it."""
    rel = os.path.relpath(path, root)
    return None if rel == ".." or rel.startswith("../") else rel


def link_text(path: Path) -> str | None:
    """Return the target text of the real or guest pseudo-symlink at `path`.

    Otherwise the result is None.
    """
    try:
        if path.is_symlink():
            return str(path.readlink())
        st = path.lstat()
        if stat.S_ISREG(st.st_mode) and st.st_size <= MAX_TARGET_BYTES:
            return guest_symlink_target(path)
    except OSError:
        return None
    return None


def _resolve(start: Path, links: list[Path] | None = None) -> Path | None:
    """Return the real path `start` names.

    It follows each link component like the OS does. A `..` after a link climbs from the
    link's destination. None on a cycle, after `_MAX_HOPS` links or when a component is
    missing. Each link followed, under its real folder, is appended to `links`.
    """
    current = Path(start.anchor or "/")
    pending = list(reversed(start.parts[1:] if start.anchor else start.parts))
    hops = 0
    while pending:
        part = pending.pop()
        if part in ("", "."):
            continue
        if part == "..":
            current = current.parent
            continue
        candidate = current / part
        text = link_text(candidate)
        if text is None:
            if not os.path.lexists(candidate):
                return None
            current = candidate
            continue
        hops += 1
        if hops > _MAX_HOPS:
            return None
        if links is not None:
            links.append(candidate)
        if text.startswith("/"):
            current = Path("/")
        pending.extend(reversed(text.split("/")))
    return current


def _link_outcome(
    link: Path, raw_target: str, rel: str, root: str, objects: Path, mtime: int
) -> EntryRow | Skipped:
    """Return the row of a link that resolves to an existing path inside the project.

    Otherwise it returns why the link is skipped. A target that is a blob link
    into the tier counts as inside.
    """
    parent = link.absolute().parent
    # The walk follows no link to the folder, so this is its real path.
    real_parent = os.path.dirname(f"{root}/{rel}")  # noqa: PTH120
    followed: list[Path] = []
    final = _resolve(parent / raw_target, followed)
    if final is None:
        # A lazy row is a tier link whose blob is not fetched yet, so it still counts.
        absolute = _lexical_target(link, raw_target)
        if not _ends_in_tier(absolute, objects):
            return Skipped(rel, "dangling")
        target = _stored_target(raw_target, absolute, real_parent)
        if link_destination(rel, target) is None:
            return Skipped(rel, "outside_root")
        return EntryRow(rel, "link", target, mtime, None)
    destination = _project_destination(final, followed, root, objects)
    if destination is None:
        return Skipped(rel, "outside_root")
    target = _stored_target(raw_target, destination, real_parent)
    if link_destination(rel, target) is None:
        return Skipped(rel, "invalid")
    return EntryRow(rel, "link", target, mtime, None)


def _project_destination(
    final: Path, followed: list[Path], root: str, objects: Path
) -> Path | None:
    """Return the project path a link resolving to `final` through `followed` names.

    The result is None when the link leaves the project. A tier blob lies outside
    it, so the project file linking into the tier stands in for it.
    """
    real_objects = Path(os.path.realpath(objects))
    if _under(str(final), str(real_objects)) is not None and final.is_file():
        # `followed` holds real paths, so a relative tier link among them names the
        # real tier; an absolute one may still name the lexical one.
        tier_links = [
            p
            for p in followed
            if _is_tier_link(p, root, real_objects) or _is_tier_link(p, root, objects)
        ]
        return tier_links[-1] if tier_links else None
    inside = _under(str(final), root)
    if inside is None or inside == "." or is_excluded(inside):
        return None
    return final


def _is_tier_link(path: Path, root: str, objects: Path) -> bool:
    """Whether `path` lies in the project and links straight to a tier object."""
    text = link_text(path)
    return (
        text is not None
        and _under(str(path), root) is not None
        and tier_digest(_lexical_target(path, text), objects) is not None
    )


def _stored_target(raw_target: str, final: Path, real_parent: str) -> str:
    """Return the raw relative text when the OS reads it as the lexical path.

    Otherwise it returns the relative path of the destination from the link's
    real folder.
    """
    if raw_target.startswith("/") or climbs_after_name(raw_target):
        return os.path.relpath(final, real_parent)
    return os.path.normpath(raw_target)


def _ends_in_tier(path: Path, objects: Path) -> bool:
    """Say whether the symlink chain from `path` ends at a tier object.

    The chain is of real or guest pseudo-symlinks. It gives up on a cycle or after
    `_MAX_HOPS` links.
    """
    seen: set[Path] = set()
    for _ in range(_MAX_HOPS):
        text = None if path in seen else link_text(path)
        if text is None:
            return False
        seen.add(path)
        try:
            path = _lexical_target(path, text)
        except OSError:
            return False
        if tier_digest(path, objects) is not None:
            return True
    return False


def _file_row(
    folder: int,
    entry: os.DirEntry[str],
    rel: str,
    source: Path,
    caches: Sequence[tuple[int, dict[str, list[Any]]]],
    hasher: Hasher,
) -> tuple[Walked, list[Any]]:
    """Return the row of a regular file and its walk state entry.

    It rehashes only when the file changed since every cache saw it.
    """
    st = entry.stat(follow_symlinks=False)
    seen = [st.st_ino, st.st_size, st.st_mtime_ns]
    digest = next(
        (
            cached[rel][3]
            for written_ns, cached in caches
            if rel in cached and cached[rel][:3] == seen and st.st_mtime_ns < written_ns
        ),
        None,
    )
    if digest is None:
        with open_regular(entry.name, dir_fd=folder) as file:
            st = os.fstat(file.fileno())
            digest = hasher(file, rel)
        seen = [st.st_ino, st.st_size, st.st_mtime_ns]
    row = Walked(
        rel,
        digest,
        st.st_size,
        st.st_mtime_ns,
        stat.S_IMODE(st.st_mode) & 0o777,
        source=source,
    )
    return row, [*seen, digest]


def _link_row(
    blob: Path, digest: str, rel: str, known: list[Any] | None, mtime_ns: int
) -> Walked | None:
    """Return the row of a link to the tier object `blob`.

    It takes size and mode from `known`, a cache entry of the blob it links to,
    when the blob cannot show them.
    """
    mode = known[4] if known is not None and len(known) == _LINK_ENTRY else LINK_MODE
    try:
        size = blob.stat().st_size
    except OSError:
        if known is None:
            log.info("skipping symlink %s: its target is missing", rel)
            return None
        log.info("keeping symlink %s: its blob left the tier", rel)
        size = known[1]
    return Walked(rel, digest, size, mtime_ns, mode, source=blob)
