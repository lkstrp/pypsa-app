"""Eviction sweep of one site's disk: tier objects, pixi envs and workdirs.

Pure filesystem code, no database and no transport. The caller supplies what is live:
the sweep only deletes what is idle and not named. Whenever a fact cannot be read,
it deletes nothing for that object.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import math
import os
import shutil
import stat
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from runner._checkpoint import checkpoint
from runner._control import (
    APP_DIR,
    DELIVERED_FILE,
    EXIT_FILE,
    PROPOSAL_FILE,
    RUNS_DIR,
)
from runner.calls import LEASES, EnvStore
from runner.contentstore import is_digest
from runner.pixi import ENV_READY_FILE
from runner.plugin.pypsa_app_snapshot import (
    NOT_THERE,
    TOUCH_INTERVAL_S,
    open_regular,
    raw_link_target,
    use_record,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Mapping

DAY_S = 86400
# Written by the hub into a projects root or store dir an exec host may share.
HUB_OWNED_MARKER = ".hub-owned"


@dataclass
class SweepResult:
    deleted: list[str] = field(default_factory=list)
    kept_bytes: int = 0


@dataclass
class _Object:
    digest: str
    path: Path
    size: int
    last_use: float


def _last_use(tier_root: Path, digest: str, st: os.stat_result) -> float:
    """Return the later of the use record's mtime and the object's ctime.

    A missing record counts as never used. Any other `OSError` propagates, since a
    record that cannot be read may name a recent use.
    """
    try:
        record = use_record(tier_root, digest).stat().st_mtime
    except FileNotFoundError:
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
                last_use = _last_use(tier_root, path.name, st)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                found.append(_Object(path.name, path, st.st_size, last_use))
    return found


def _delete(tier_root: Path, obj: _Object, started: float) -> bool:
    checkpoint("runner.sitesweep.object_rechecking")
    if _fill_held(obj.path.with_name(f"{obj.digest}.partial")):
        return False
    # A run or turn that used the object since the pass began keeps it. A use inside
    # the touch throttle leaves its record up to TOUCH_INTERVAL_S old, so that counts.
    try:
        last_use = _last_use(tier_root, obj.digest, obj.path.lstat())
        if last_use > started - TOUCH_INTERVAL_S:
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


def _evict(
    candidates: list[_Object],
    total: int,
    *,
    now: float,
    idle_days: float | None,
    cap_bytes: int | None,
    delete: Callable[[_Object], bool],
) -> tuple[list[_Object], int]:
    """Run `delete` over the idle objects, then the least recently used.

    The latter go until under the cap. Returns the objects it deleted and the bytes
    left.
    """
    gone: list[_Object] = []
    survivors: list[_Object] = []
    for obj in candidates:
        idle = idle_days is not None and now - obj.last_use > idle_days * DAY_S
        if idle and delete(obj):
            total -= obj.size
            gone.append(obj)
        else:
            survivors.append(obj)
    for obj in survivors:
        if cap_bytes is None or total <= cap_bytes:
            break
        if delete(obj):
            total -= obj.size
            gone.append(obj)
    return gone, total


def sweep(
    tier_root: Path,
    *,
    cap_bytes: int | None,
    idle_days: float | None,
    protect: Collection[str],
    now: float | None = None,
    started: float | None = None,
    rescan: Callable[[], Collection[str]] | None = None,
) -> SweepResult:
    """Delete idle tier objects, then the least recently used until under the cap.

    An object in `protect` or held by a `Fill` claim is never deleted, even when that
    leaves the tier over the cap. `None` disables a limit.

    `now` is the idle clock. `started` is when the pass began, before `protect` was
    computed, and an object used since `started - TOUCH_INTERVAL_S` is kept. It
    defaults to `now`. `rescan` re-reads the digests the pending proposals name once
    the victims are chosen, and what it names is dropped from them.
    """
    now = time.time() if now is None else now
    started = now if started is None else started
    objects = sorted(_objects(tier_root), key=lambda o: o.last_use)
    result = SweepResult()
    total = sum(o.size for o in objects)
    candidates = [o for o in objects if o.digest not in protect]

    def evict(
        candidates: list[_Object], delete: Callable[[_Object], bool]
    ) -> tuple[list[_Object], int]:
        return _evict(
            candidates,
            total,
            now=now,
            idle_days=idle_days,
            cap_bytes=cap_bytes,
            delete=delete,
        )

    if rescan is not None:
        planned, _ = evict(candidates, lambda _o: True)
        if planned:
            late = set(rescan())
            candidates = [o for o in candidates if o.digest not in late]
    gone, total = evict(candidates, lambda o: _delete(tier_root, o, started))
    result.deleted = [o.digest for o in gone]
    result.kept_bytes = total
    return result


def _link_digest(target: str) -> str | None:
    """Return the digest a tier-object symlink target names, else None."""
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
        with open_regular(path) as file:
            text = file.read()
    except OSError as exc:
        if exc.errno not in NOT_THERE:
            raise
        return set()
    # An unreadable proposal names unknown blobs, so raise rather than sweep on a guess.
    document = json.loads(text)
    digests = {f["hash"] for f in document.get("files", [])}
    digests |= {b["hash"] for b in document.get("blobs", [])}
    return {d for d in digests if isinstance(d, str)}


def _raise(error: OSError) -> None:
    raise error


def live_digests(workdirs: Iterable[Path], control_dirs: Iterable[Path]) -> set[str]:
    """Collect the digests the sweep must keep.

    These are the tier objects linked from `workdirs`, and every hash an
    undelivered `proposal.json` in `control_dirs` names.

    Raises `ValueError` on a proposal file that cannot be parsed and `OSError` on a
    directory or link that cannot be read, and the caller skips the sweep then.
    """
    live: set[str] = set()
    for workdir in workdirs:
        for dirpath, dirnames, filenames in os.walk(
            workdir, followlinks=False, onerror=_raise
        ):
            for name in (*dirnames, *filenames):
                target = raw_link_target(Path(dirpath, name))
                if target is not None and (digest := _link_digest(target)):
                    live.add(digest)
    for control in control_dirs:
        live |= _proposal_digests(control)
    return live


TRASH_PREFIX = ".gone-"


def _ready_age(env: Path, now: float) -> float | None:
    """Seconds since the env's ready file was last used, `None` if it has none."""
    try:
        return now - (env / ENV_READY_FILE).stat().st_mtime
    except OSError:
        return None


def _clear_trash(entries: Iterable[Path]) -> list[str]:
    """Remove the `.gone-<digest>` dirs a failed removal left, returning the digests."""
    cleared: list[str] = []
    for trash in entries:
        digest = trash.name.removeprefix(TRASH_PREFIX)
        if not trash.name.startswith(TRASH_PREFIX) or not is_digest(digest):
            continue
        shutil.rmtree(trash, ignore_errors=True)
        if not trash.exists():
            cleared.append(digest)
    return cleared


def prune_envs(
    envs_dir: Path,
    keep: Collection[str],
    idle_days: float,
    now: float | None = None,
) -> list[str]:
    """Remove `<envs_dir>/<digest>` not in `keep` whose ready file is idle.

    Idle means past `idle_days`. An env whose install lock is held is skipped. Returns
    the digests.

    Under the install lock the ready file is read again and the env is renamed to
    `<envs_dir>/.gone-<digest>` before `rmtree`, so a failed removal never leaves a
    half-deleted env at its digest. Every pass first removes leftover `.gone-*` dirs
    and reports them. `ready` is never recreated.
    """
    now = time.time() if now is None else now
    cutoff = idle_days * DAY_S
    try:
        entries = sorted(envs_dir.iterdir())
    except OSError:
        return []
    removed = _clear_trash(entries)
    for env in entries:
        if not is_digest(env.name) or env.name in keep or env.is_symlink():
            continue
        age = _ready_age(env, now)
        if age is None or age <= cutoff:
            continue
        checkpoint("runner.sitesweep.env_locking")
        lock = EnvStore._try_lock(envs_dir / f"{env.name}.lock")  # noqa: SLF001
        if lock is None:
            continue
        try:
            # A launch may have reused or removed the env since the read above.
            age = _ready_age(env, now)
            checkpoint("runner.sitesweep.env_age_rechecked")
            if age is None or age <= cutoff:
                continue
            trash = envs_dir / f"{TRASH_PREFIX}{env.name}"
            env.rename(trash)
            # A fast-path reuse touches `ready` before confirming it, so a fresh
            # stamp here means a launch took the env between the read and the rename.
            # Under the lock no install can race the move back, and a launch meanwhile
            # finds `ready` missing and waits on the lock.
            age = _ready_age(trash, now)
            if age is not None and age <= cutoff:
                trash.rename(env)
                continue
            shutil.rmtree(trash)
            removed.append(env.name)
        except OSError:
            pass
        finally:
            EnvStore._unlock(lock)  # noqa: SLF001
    return removed


def _workdir_stats(
    path: Path, stamped: Mapping[Path, float] | None = None
) -> tuple[float, int]:
    """Newest mtime or ctime in the tree and its bytes; symlinks count no bytes.

    A directory in `stamped` counts only once it moved past the stamp recorded
    for it, the one the sweep left by removing a workdir inside it.
    """
    stamped = stamped or {}
    newest = 0.0
    size = 0
    for dirpath, dirnames, filenames in os.walk(path, followlinks=False):
        for name in (".", *dirnames, *filenames):
            entry = Path(dirpath, name)
            try:
                st = os.lstat(entry)
            except OSError:
                continue
            moved = max(st.st_mtime, st.st_ctime)
            if moved > stamped.get(entry, -math.inf):
                newest = max(newest, moved)
            if stat.S_ISREG(st.st_mode):
                size += st.st_size
    return newest, size


def _controls_now(path: Path) -> frozenset[Path] | None:
    """Return the workdir's run control dirs, `None` when they cannot be listed."""
    try:
        return frozenset(control_dirs(path))
    except OSError:
        return None


def _remove_if_unchanged(
    path: Path,
    newest: float,
    controls: frozenset[Path],
    stamped: Mapping[Path, float] | None = None,
) -> bool:
    """Remove `path` under a removal lease if nothing moved since it was measured.

    A call in the workdir, a live run, a control dir that appeared or a newer file
    keeps it. The checks repeat under the lease, which stops a call starting
    mid-removal.
    """
    resolved = path.resolve()
    if not LEASES.try_remove(resolved):
        return False
    try:
        if _controls_now(path) != controls or has_live_run(path):
            return False
        checkpoint("runner.sitesweep.workdir_rechecking")
        if _workdir_stats(path, stamped)[0] > newest:
            return False
        return _remove_tree(path)
    finally:
        LEASES.done_removing(resolved)


def prune_workdirs(
    root: Path,
    live: Collection[Path],
    idle_days: float | None,
    cap_bytes: int | None,
    now: float | None = None,
    *,
    candidates: Iterable[Path] | None = None,
) -> list[str]:
    """Remove materialised workdirs for a compute site.

    Never a `live` one, one holding it or one below it. First those idle past
    `idle_days` go, then the least recently used until the rest fit `cap_bytes`.

    By default the candidates are the children of `root`. With `candidates`, only
    those paths, anywhere under `root`, are considered and nothing else is touched.
    A workdir a call is using is skipped, and one that changed since it was
    measured is kept. Returns the removed paths relative to `root`.
    """
    now = time.time() if now is None else now
    live_paths = {Path(p).resolve() for p in live}
    if candidates is None:
        try:
            entries = sorted(root.iterdir())
        except OSError:
            return []
    else:
        entries = list(candidates)
    rows: list[tuple[float, int, Path, frozenset[Path]]] = []
    for entry in entries:
        if entry.is_symlink() or not entry.is_dir():
            continue
        controls = _controls_now(entry)
        if controls is None:
            continue
        newest, size = _workdir_stats(entry)
        checkpoint("runner.sitesweep.workdir_measured")
        rows.append((newest, size, entry, controls))
    # A nested candidate is never newer than one enclosing it, so on a tie the
    # deeper one goes first and the enclosing one discounts its removal.
    rows.sort(key=lambda r: (r[0], -len(r[2].parts)))
    total = sum(r[1] for r in rows)
    removed: list[str] = []
    rest: list[tuple[float, int, Path, frozenset[Path]]] = []
    # Removing a nested candidate stamps the directory holding it. An enclosing
    # candidate discounts that stamp alone, so any other write still keeps it.
    stamps: dict[Path, dict[Path, float]] = {}

    def drop(row: tuple[float, int, Path, frozenset[Path]]) -> bool:
        newest, _size, entry, controls = row
        # A candidate may have gone with an enclosing one removed earlier.
        if not entry.exists():
            return False
        if not _remove_if_unchanged(entry, newest, controls, stamps.get(entry)):
            return False
        removed.append(os.path.relpath(entry, root))
        try:
            st = os.lstat(entry.parent)
        except OSError:
            return True
        stamp = max(st.st_mtime, st.st_ctime)
        for other in rows:
            if other[2] != entry and entry.is_relative_to(other[2]):
                held = stamps.setdefault(other[2], {})
                held[entry.parent] = max(held.get(entry.parent, stamp), stamp)
        return True

    for row in rows:
        newest, size, entry, _controls = row
        resolved = entry.resolve()
        if any(
            p.is_relative_to(resolved) or resolved.is_relative_to(p) for p in live_paths
        ):
            continue
        idle = idle_days is not None and now - newest > idle_days * DAY_S
        if idle and drop(row):
            total -= size
            continue
        rest.append(row)
    for row in rest:
        if cap_bytes is None or total <= cap_bytes:
            break
        if drop(row):
            total -= row[1]
    return removed


def _remove_tree(path: Path) -> bool:
    try:
        shutil.rmtree(path)
    except OSError:
        return False
    return True


def control_dirs(workdir: Path) -> list[Path]:
    """Return the run control directories under `workdir`, none when it has no runs.

    Raises `OSError` when the listing fails for any other reason, since a run may
    sit behind it.
    """
    try:
        return sorted(p for p in (workdir / APP_DIR / RUNS_DIR).iterdir() if p.is_dir())
    except (FileNotFoundError, NotADirectoryError):
        return []


def undelivered(controls: Iterable[Path]) -> list[Path]:
    """Return the control directories whose proposal has not been delivered."""
    return [c for c in controls if not (c / DELIVERED_FILE).exists()]


def pending_proposal_digests(workdirs: Iterable[Path]) -> set[str]:
    """Every hash the undelivered proposals under `workdirs` name, read afresh.

    Raises like `live_digests` and `control_dirs`.
    """
    controls = [c for w in workdirs for c in undelivered(control_dirs(w))]
    return live_digests([], controls)


def has_undelivered_proposal(workdir: Path) -> bool:
    """Whether a run in `workdir` left a proposal that was never delivered."""
    try:
        controls = control_dirs(workdir)
    except OSError:
        return True
    return any((c / PROPOSAL_FILE).exists() for c in undelivered(controls))


def hub_owned(directory: Path) -> bool:
    """Say whether the hub marked `directory` as its own.

    A sweep on another host that shares the volume then leaves it to the hub sweep.
    """
    return (directory / HUB_OWNED_MARKER).exists()


def mark_hub_owned(directory: Path) -> None:
    """Mark `directory` as the hub's."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / HUB_OWNED_MARKER).touch()


def has_live_run(workdir: Path) -> bool:
    """Say whether a run in `workdir` has no exit file yet.

    A run that died without writing one counts as live, so the sweep errs on
    keeping its workdir.
    """
    try:
        controls = control_dirs(workdir)
    except OSError:
        return True
    for control in controls:
        try:
            with open_regular(control / EXIT_FILE) as file:
                if not file.read().strip():
                    return True
        except OSError:
            return True
    return False
