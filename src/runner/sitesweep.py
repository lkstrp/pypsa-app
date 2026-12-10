"""Eviction sweep of one site's disk: tier objects, pixi envs and workdirs.

Pure filesystem code, no database and no transport. The caller supplies what is live:
the sweep only deletes what is idle and not named. Whenever a fact cannot be read,
it deletes nothing for that object.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import shutil
import stat
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from runner.contentstore import is_digest
from runner.control import (
    APP_DIR,
    DELIVERED_FILE,
    EXIT_FILE,
    PROPOSAL_FILE,
    RUNS_DIR,
)
from runner.envstore import EnvStore
from runner.pixi import ENV_READY_FILE
from runner.plugin.pypsa_app_snapshot.uses import use_record

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable

DAY_S = 86400
# Written by the hub into a projects root or store dir an exec host may share.
HUB_OWNED_MARKER = ".hub-owned"


@dataclass
class SweepResult:
    deleted: list[str] = field(default_factory=list)
    freed_bytes: int = 0
    kept_bytes: int = 0


@dataclass
class _Object:
    digest: str
    path: Path
    size: int
    last_use: float


def _last_use(tier_root: Path, digest: str, st: os.stat_result) -> float:
    """The later of the use record's mtime and the object's ctime."""
    try:
        record = use_record(tier_root, digest).stat().st_mtime
    except OSError:
        record = 0.0
    return max(record, st.st_ctime)


def _fill_held(marker: Path) -> bool:
    """Whether a `Fill` holds `marker`; an unreadable answer counts as held."""
    try:
        fd = os.open(marker, os.O_RDWR)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    finally:
        os.close(fd)
    return False


def _objects(tier_root: Path) -> list[_Object]:
    found: list[_Object] = []
    base = tier_root / "objects"
    try:
        shards = [s for s in base.iterdir() if s.is_dir() and len(s.name) == 2]  # noqa: PLR2004
    except OSError:
        return found
    for shard in shards:
        try:
            entries = list(shard.iterdir())
        except OSError:
            continue
        for path in entries:
            if not is_digest(path.name) or path.name[:2] != shard.name:
                continue
            try:
                st = path.lstat()
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                found.append(
                    _Object(
                        path.name, path, st.st_size, _last_use(tier_root, path.name, st)
                    )
                )
    return found


def _delete(tier_root: Path, obj: _Object, started: float) -> bool:
    if _fill_held(obj.path.with_name(f"{obj.digest}.partial")):
        return False
    # A run or turn that linked the object since the pass began keeps it.
    try:
        if _last_use(tier_root, obj.digest, obj.path.lstat()) > started:
            return False
    except OSError:
        return False
    try:
        obj.path.unlink()
    except OSError:
        return False
    with contextlib.suppress(OSError):
        use_record(tier_root, obj.digest).unlink()
    return True


def sweep(
    tier_root: Path,
    *,
    cap_bytes: int | None,
    idle_days: float | None,
    protect: Collection[str],
    now: float | None = None,
) -> SweepResult:
    """Delete idle tier objects, then the least recently used until under the cap.

    An object in `protect` or held by a `Fill` claim is never deleted, even when that
    leaves the tier over the cap. `None` disables a limit.
    """
    now = time.time() if now is None else now
    started = now
    objects = sorted(_objects(tier_root), key=lambda o: o.last_use)
    result = SweepResult()
    total = sum(o.size for o in objects)
    candidates = [o for o in objects if o.digest not in protect]
    survivors: list[_Object] = []
    for obj in candidates:
        idle = idle_days is not None and now - obj.last_use > idle_days * DAY_S
        if idle and _delete(tier_root, obj, started):
            total -= obj.size
            result.deleted.append(obj.digest)
            result.freed_bytes += obj.size
        else:
            survivors.append(obj)
    for obj in survivors:
        if cap_bytes is None or total <= cap_bytes:
            break
        if _delete(tier_root, obj, started):
            total -= obj.size
            result.deleted.append(obj.digest)
            result.freed_bytes += obj.size
    result.kept_bytes = total
    return result


def _link_digest(target: str) -> str | None:
    """The digest a tier-object symlink target names, else None."""
    path = Path(target)
    digest = path.name
    if (
        is_digest(digest)
        and path.parent.name == digest[:2]
        and path.parent.parent.name == "objects"
    ):
        return digest
    return None


def _proposal_digests(control_dir: Path) -> set[str]:
    path = control_dir / PROPOSAL_FILE
    try:
        text = path.read_text()
    except FileNotFoundError:
        return set()
    # An unreadable proposal names unknown blobs, so raise rather than sweep on a guess.
    document = json.loads(text)
    digests = {f["hash"] for f in document.get("files", [])}
    digests |= {b["hash"] for b in document.get("blobs", [])}
    if document.get("bundle_hash"):
        digests.add(document["bundle_hash"])
    return {d for d in digests if isinstance(d, str)}


def live_digests(workdirs: Iterable[Path], control_dirs: Iterable[Path]) -> set[str]:
    """Digests the sweep must keep: tier objects linked from `workdirs`, and every
    hash an undelivered `proposal.json` in `control_dirs` names.

    Raises on a proposal file that cannot be parsed.
    """
    live: set[str] = set()
    for workdir in workdirs:
        for dirpath, dirnames, filenames in os.walk(workdir, followlinks=False):
            for name in (*dirnames, *filenames):
                path = Path(dirpath, name)
                if path.is_symlink():
                    with contextlib.suppress(OSError):
                        digest = _link_digest(str(path.readlink()))
                        if digest:
                            live.add(digest)
    for control in control_dirs:
        live |= _proposal_digests(control)
    return live


def prune_envs(
    envs_dir: Path,
    keep: Collection[str],
    idle_days: float,
    now: float | None = None,
) -> list[str]:
    """Remove `<envs_dir>/<digest>` not in `keep` whose ready file is idle past
    `idle_days`, skipping an env whose install lock is held. Returns the digests."""
    now = time.time() if now is None else now
    removed: list[str] = []
    try:
        entries = sorted(envs_dir.iterdir())
    except OSError:
        return removed
    for env in entries:
        if not is_digest(env.name) or env.name in keep or env.is_symlink():
            continue
        try:
            idle = now - (env / ENV_READY_FILE).stat().st_mtime > idle_days * DAY_S
        except OSError:
            continue
        if not idle:
            continue
        lock = EnvStore._try_lock(envs_dir / f"{env.name}.lock")  # noqa: SLF001
        if lock is None:
            continue
        try:
            (env / ENV_READY_FILE).unlink()
            shutil.rmtree(env)
            removed.append(env.name)
        except OSError:
            pass
        finally:
            EnvStore._unlock(lock)  # noqa: SLF001
    return removed


def _workdir_stats(path: Path) -> tuple[float, int]:
    """Newest mtime or ctime in the tree and its bytes; symlinks count no bytes."""
    newest = 0.0
    size = 0
    for dirpath, dirnames, filenames in os.walk(path, followlinks=False):
        for name in (".", *dirnames, *filenames):
            try:
                st = os.lstat(Path(dirpath, name))
            except OSError:
                continue
            newest = max(newest, st.st_mtime, st.st_ctime)
            if stat.S_ISREG(st.st_mode):
                size += st.st_size
    return newest, size


def prune_workdirs(
    root: Path,
    live: Collection[Path],
    idle_days: float | None,
    cap_bytes: int | None,
    now: float | None = None,
) -> list[str]:
    """Remove materialised workdirs under `root` for a compute site, never a `live`
    one: first those idle past `idle_days`, then the least recently used until the
    rest fit `cap_bytes`. Returns the removed names."""
    now = time.time() if now is None else now
    live_paths = {Path(p).resolve() for p in live}
    try:
        entries = sorted(root.iterdir())
    except OSError:
        return []
    rows: list[tuple[float, int, Path]] = []
    for entry in entries:
        if entry.is_symlink() or not entry.is_dir():
            continue
        newest, size = _workdir_stats(entry)
        rows.append((newest, size, entry))
    rows.sort(key=lambda r: r[0])
    total = sum(r[1] for r in rows)
    removed: list[str] = []
    rest: list[tuple[float, int, Path]] = []
    for row in rows:
        newest, size, entry = row
        if entry.resolve() in live_paths:
            continue
        idle = idle_days is not None and now - newest > idle_days * DAY_S
        if idle and _remove_tree(entry):
            removed.append(entry.name)
            total -= size
            continue
        rest.append(row)
    for _newest, size, entry in rest:
        if cap_bytes is None or total <= cap_bytes:
            break
        if _remove_tree(entry):
            removed.append(entry.name)
            total -= size
    return removed


def _remove_tree(path: Path) -> bool:
    try:
        shutil.rmtree(path)
    except OSError:
        return False
    return True


def control_dirs(workdir: Path) -> list[Path]:
    """The run control directories under `workdir`, none when it has no runs."""
    try:
        return sorted(p for p in (workdir / APP_DIR / RUNS_DIR).iterdir() if p.is_dir())
    except OSError:
        return []


def undelivered(controls: Iterable[Path]) -> list[Path]:
    """The control directories whose proposal has not been delivered."""
    return [c for c in controls if not (c / DELIVERED_FILE).exists()]


def has_undelivered_proposal(workdir: Path) -> bool:
    """Whether a run in `workdir` left a proposal that was never delivered."""
    return any((c / PROPOSAL_FILE).exists() for c in undelivered(control_dirs(workdir)))


def hub_owned(directory: Path) -> bool:
    """Whether the hub marked `directory` as its own, so a sweep on another host that
    shares the volume leaves it to the hub sweep."""
    return (directory / HUB_OWNED_MARKER).exists()


def mark_hub_owned(directory: Path) -> None:
    """Mark `directory` as the hub's."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / HUB_OWNED_MARKER).touch()


def has_live_run(workdir: Path) -> bool:
    """Whether a run in `workdir` has no exit file yet. A run that died without
    writing one counts as live, so the sweep errs on keeping its workdir."""
    for control in control_dirs(workdir):
        try:
            if not (control / EXIT_FILE).read_text().strip():
                return True
        except OSError:
            return True
    return False
