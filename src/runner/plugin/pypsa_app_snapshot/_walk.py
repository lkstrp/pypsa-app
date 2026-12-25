"""List a workdir as snapshot rows, rehashing only what changed since the last walk."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import stat
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from ._client import EntryRow, FileRow
from ._guest_stat import MAX_TARGET_BYTES, guest_symlink_target, raw_link_target
from ._rules import (
    climbs_after_name,
    holds_excluded,
    is_excluded,
    link_destination,
    matches_any,
    path_problem,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

log = logging.getLogger(__name__)

STATE_DIR = Path(".pypsa-app") / "state"
WALK_STATE = STATE_DIR / "walk.json"
_CHUNK = 1 << 20
# The mode a link into the tier reports: the blob is shared, so it carries none.
LINK_MODE = 0o644
_LINK_ENTRY = 5
# The kernel's own limit on links followed in one lookup.
_MAX_HOPS = 40


@dataclass(frozen=True)
class Walked(FileRow):
    """A row with the file its bytes are read from."""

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


def hash_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(_CHUNK):
            h.update(chunk)
    return h.hexdigest()


def tier_object(tier: Path, digest: str) -> Path:
    return tier / "objects" / digest[:2] / digest


def load_state(workdir: Path) -> tuple[int, dict[str, list[Any]]]:
    """Load the saved `(written_ns, entries)`, empty when absent or unreadable."""
    try:
        state = json.loads((workdir / WALK_STATE).read_text())
        return int(state["written_ns"]), dict(state["entries"])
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


def _tier_digest(target: Path, objects: Path) -> str | None:
    """Return the hash a target `<tier>/objects/<aa>/<hash>` names, else None."""
    if target.parent.parent != objects or target.parent.name != target.name[:2]:
        return None
    return target.name


def walk(
    workdir: Path,
    tier: Path,
    *,
    hasher: Callable[[Path], str] | None = None,
    exclude: Sequence[str] = (),
) -> WalkResult:
    """Walk every file, empty folder and in-project link of `workdir`.

    Only those outside the excludes count. The result is sorted by path, rehashing only
    what changed since the saved state. What the snapshot cannot hold is listed as
    skipped.
    """
    hasher = hasher or hash_file
    started = fs_now_ns(workdir)
    written_ns, known = load_state(workdir)
    objects = Path(os.path.normpath(tier.absolute() / "objects"))
    roots = (os.path.normpath(workdir.absolute()), os.path.realpath(workdir))
    rows: list[Walked] = []
    entries: dict[str, list[Any]] = {}
    other: list[EntryRow] = []
    skipped: list[Skipped] = []

    def scan(directory: Path, prefix: str) -> bool:
        """Whether the directory yielded a file row or an entry."""
        before = len(rows) + len(other)
        with os.scandir(directory) as it:
            children = sorted(it, key=lambda e: e.name)
        for entry in children:
            rel = f"{prefix}{entry.name}"
            if is_excluded(rel) or matches_any(rel, exclude):
                continue
            raw_target = _raw_link_target(entry)
            if path_problem(rel) == "invalid":
                skipped.append(Skipped(rel, "invalid"))
            elif raw_target is not None:
                _scan_link(entry, raw_target, rel)
            elif entry.is_dir(follow_symlinks=False):
                if not scan(Path(entry.path), f"{rel}/") and not holds_excluded(rel):
                    other.append(_dir_row(entry, rel))
            elif entry.is_file(follow_symlinks=False):
                row, state = _file_row(entry, rel, known.get(rel), written_ns, hasher)
                rows.append(row)
                entries[rel] = state
            else:
                skipped.append(Skipped(rel, "special"))
        return len(rows) + len(other) > before

    def _scan_link(entry: os.DirEntry[str], raw_target: str, rel: str) -> None:
        link = Path(entry.path)
        # A restore would replace the folder holding an excluded path, so the hub
        # refuses any row there.
        if holds_excluded(rel):
            skipped.append(Skipped(rel, "outside_root"))
            return
        if _tier_digest(_lexical_target(link, raw_target), objects) is not None:
            row = _link_row(link, raw_target, rel, objects, known.get(rel))
            if row is None:
                skipped.append(Skipped(rel, "dangling"))
                return
            rows.append(row)
            entries[rel] = [0, row.size, row.mtime_ns, row.hash, row.mode]
            return
        outcome = _link_outcome(link, raw_target, rel, roots, objects)
        if isinstance(outcome, Skipped):
            skipped.append(outcome)
        else:
            other.append(outcome)

    scan(workdir, "")
    other = sorted(_without_leftovers(workdir, other), key=lambda e: e.path)
    save_state(
        workdir,
        started,
        entries,
        {e.path: ["dir"] if e.kind == "dir" else ["link", e.target] for e in other},
    )
    return WalkResult(rows, other, skipped)


def _without_leftovers(workdir: Path, other: list[EntryRow]) -> list[EntryRow]:
    """Drop the folder rows that only stand for a nested `.git`, which a prune keeps.

    A folder the saved state lists stays, as the snapshot placed it.
    """
    saved = load_other(workdir)
    return [
        e
        for e in other
        if e.kind != "dir"
        or e.path in saved
        or all(p.name.casefold() != ".git" for p in (workdir / e.path).iterdir())
    ]


def _dir_row(entry: os.DirEntry[str], rel: str) -> EntryRow:
    st = entry.stat(follow_symlinks=False)
    return EntryRow(rel, "dir", None, st.st_mtime_ns, stat.S_IMODE(st.st_mode))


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
    link: Path, raw_target: str, rel: str, roots: tuple[str, str], objects: Path
) -> EntryRow | Skipped:
    """Return the row of a link that resolves to an existing path inside the project.

    Otherwise it returns why the link is skipped. A target that is a blob link
    into the tier counts as inside.
    """
    parent = link.absolute().parent
    mtime = link.lstat().st_mtime_ns
    followed: list[Path] = []
    final = _resolve(parent / raw_target, followed)
    if final is None:
        # A lazy row is a tier link whose blob is not fetched yet, so it still counts.
        absolute = _lexical_target(link, raw_target)
        if not _ends_in_tier(absolute, objects):
            return Skipped(rel, "dangling")
        target = _stored_target(raw_target, absolute, os.path.realpath(parent))
        if link_destination(rel, target) is None:
            return Skipped(rel, "outside_root")
        return EntryRow(rel, "link", target, mtime, None)
    destination = _project_destination(final, followed, roots[1], objects)
    if destination is None:
        return Skipped(rel, "outside_root")
    target = _stored_target(raw_target, destination, os.path.realpath(parent))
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
        and _tier_digest(_lexical_target(path, text), objects) is not None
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
        if _tier_digest(path, objects) is not None:
            return True
    return False


def _file_row(
    entry: os.DirEntry[str],
    rel: str,
    cached: list[Any] | None,
    written_ns: int,
    hasher: Callable[[Path], str],
) -> tuple[Walked, list[Any]]:
    """Return the row of a regular file and its walk state entry.

    It rehashes only when the file changed since the last walk.
    """
    st = entry.stat(follow_symlinks=False)
    if (
        cached is not None
        and cached[:3] == [st.st_ino, st.st_size, st.st_mtime_ns]
        and st.st_mtime_ns < written_ns
    ):
        digest = cached[3]
    else:
        digest = hasher(Path(entry.path))
    row = Walked(
        rel,
        digest,
        st.st_size,
        st.st_mtime_ns,
        stat.S_IMODE(st.st_mode),
        source=Path(entry.path),
    )
    return row, [st.st_ino, st.st_size, st.st_mtime_ns, digest]


def _raw_link_target(entry: os.DirEntry[str]) -> str | None:
    """Return the target text of a symlink or a microvm guest's pseudo-symlink.

    Otherwise None. Takes the entry's cached `lstat`, which `_file_row` reuses.
    """
    return raw_link_target(Path(entry.path), entry.stat(follow_symlinks=False))


def _link_row(
    link: Path, raw_target: str, rel: str, objects: Path, known: list[Any] | None
) -> Walked | None:
    """Return the row of a tier link.

    It takes size and mode from its walk state entry `known` when the blob cannot
    show them.
    """
    target = _lexical_target(link, raw_target)
    digest = _tier_digest(target, objects)
    if digest is None:
        return None
    same = known if known is not None and known[3:4] == [digest] else None
    mode = same[4] if same is not None and len(same) == _LINK_ENTRY else LINK_MODE
    try:
        size = target.stat().st_size
    except OSError:
        if same is None:
            log.info("skipping symlink %s: its target is missing", rel)
            return None
        log.info("keeping symlink %s: its blob left the tier", rel)
        size = same[1]
    return Walked(
        rel,
        digest,
        size,
        link.lstat().st_mtime_ns,
        mode,
        source=target,
    )
