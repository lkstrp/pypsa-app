"""Eviction sweep of one site's disk: tier objects, pixi envs and workdirs.

Pure filesystem code, no database and no transport. The caller supplies what is live:
the sweep only deletes what is idle and not named. An object or env whose state cannot
be read is kept. A workdir whose state cannot be read holds back only what it names.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import logging
import math
import os
import shutil
import stat
import time
import uuid
from collections import defaultdict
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
from runner._dirwalk import Dir, dir_at, unlock, walk
from runner._errors import EnvInstallError
from runner.calls import LEASES, EnvStore
from runner.cappedread import RefusedFileError, read_capped
from runner.contentstore import is_digest
from runner.pixi import ENV_READY_FILE, lock_hash
from runner.plugin.pypsa_app_snapshot import (
    TOUCH_INTERVAL_S,
    USES_DIR,
    raw_link_target,
    use_record,
)
from runner.sitetier import OBJECTS_SUBDIR, STORAGE_SUBDIR

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Mapping

logger = logging.getLogger(__name__)

DAY_S = 86400
# Room for a proposal at the entry limit with long paths.
PROPOSAL_MAX_BYTES = 128 * 1024 * 1024
PROPOSAL_MAX_ENTRIES = 100_000
# Parsed, a value takes many times its bytes. A proposal at the entry limit holds
# about 1.8 million.
_PROPOSAL_MAX_VALUES = 2_500_000
# An exit file holds a status number.
_EXIT_MAX_BYTES = 64
# The output cache's entries, a pointer file or a tree of them per key.
_INDEX_SUBDIR = "index"
# What a removal renames its directory to first.
TRASH_PREFIX = ".gone-"
# Written by the hub into a projects root or store dir an exec host may share.
HUB_OWNED_MARKER = ".hub-owned"


@dataclass
class SweepResult:
    deleted: list[str] = field(default_factory=list)
    kept_bytes: int = 0
    strays_deleted: int = 0


@dataclass
class _Object:
    digest: str
    path: Path
    size: int
    last_use: float
    inode: tuple[int, int]


def _last_use(tier_root: Path, digest: str, st: os.stat_result, now: float) -> float:
    """Return the later of the use record's mtime and the object's ctime.

    A record that is missing, or ahead of the clock, counts as never used, since runs
    can write any mtime. Any other `OSError` propagates, since a record that cannot be
    read may name a recent use.
    """
    try:
        record = use_record(tier_root, digest).lstat().st_mtime
    except FileNotFoundError:
        record = 0.0
    if record > max(time.time(), now) + TOUCH_INTERVAL_S:
        record = 0.0
    return max(record, st.st_ctime)


def _open_marker(name: str | Path, flags: int, dir_fd: int | None = None) -> int:
    """Open a `.partial` marker, restoring the owner access a run took away."""
    try:
        return os.open(name, flags, dir_fd=dir_fd)
    except PermissionError:
        unlock(name, dir_fd)
        return os.open(name, flags, dir_fd=dir_fd)


def _fill_held(marker: Path) -> bool:
    """Whether a `Fill` holds `marker`; an unreadable answer counts as held."""
    try:
        fd = _open_marker(marker, os.O_RDWR)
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


def _objects(tier_root: Path, now: float) -> list[_Object]:
    found: list[_Object] = []
    base = tier_root / OBJECTS_SUBDIR
    try:
        if base.is_symlink():
            return found
        shards = [
            s
            for s in base.iterdir()
            if len(s.name) == 2 and not s.is_symlink() and s.is_dir()  # noqa: PLR2004
        ]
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
                last_use = _last_use(tier_root, path.name, st, now)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                inode = (st.st_dev, st.st_ino)
                found.append(_Object(path.name, path, st.st_size, last_use, inode))
    return found


def _delete(tier_root: Path, obj: _Object, started: float, now: float) -> bool:
    checkpoint("runner.sitesweep.object_rechecking")
    if _fill_held(obj.path.with_name(f"{obj.digest}.partial")):
        return False
    # A run or turn that used the object since the pass began keeps it. A use inside
    # the touch throttle leaves its record up to TOUCH_INTERVAL_S old, so that counts.
    try:
        last_use = _last_use(tier_root, obj.digest, obj.path.lstat(), now)
        if last_use > started - TOUCH_INTERVAL_S:
            return False
    except OSError:
        return False
    shard = obj.digest[:2]
    try:
        with dir_at(tier_root, OBJECTS_SUBDIR, shard) as fd:
            os.unlink(obj.digest, dir_fd=fd)
    except OSError:
        return False
    with contextlib.suppress(OSError), dir_at(tier_root, USES_DIR, shard) as fd:
        os.unlink(obj.digest, dir_fd=fd)
    return True


def _in_shard(rel: tuple[str, ...], base: str, digest: str) -> bool:
    """Whether the directory `rel` is where `base` keeps `digest`."""
    return is_digest(digest) and rel == (base, digest[:2])


def _is_stray(
    tier_root: Path, rel: tuple[str, ...], name: str, st: os.stat_result
) -> bool:
    """Whether a non-directory is neither an object nor an object's use record."""
    if not stat.S_ISREG(st.st_mode):
        return True
    if _in_shard(rel, OBJECTS_SUBDIR, name):
        return False
    # A record is always empty, so one a run wrote data into is a stray.
    if st.st_size == 0 and _in_shard(rel, USES_DIR, name):
        try:
            obj = (tier_root / OBJECTS_SUBDIR / name[:2] / name).lstat()
        except FileNotFoundError:
            return True
        return not stat.S_ISREG(obj.st_mode)
    return True


def _removable(directory: tuple[str, ...]) -> bool:
    """Whether an empty `directory` may go.

    The tier's top level stays, and so do the shards, since a `Fill` or a use record
    is created in one right after its `mkdir`.
    """
    if len(directory) == 1:
        return False
    return not (
        len(directory) == 2  # noqa: PLR2004
        and directory[0] in (OBJECTS_SUBDIR, USES_DIR)
        and len(directory[1]) == 2  # noqa: PLR2004
    )


def _unlink_stray(
    rel: tuple[str, ...], name: str, st: os.stat_result, dir_fd: int
) -> bool:
    """Unlink a stray, unless it is a `.partial` marker a `Fill` holds."""
    digest = name.removesuffix(".partial")
    if not (
        digest != name
        and stat.S_ISREG(st.st_mode)
        and _in_shard(rel, OBJECTS_SUBDIR, digest)
    ):
        os.unlink(name, dir_fd=dir_fd)
        return True
    fd = _open_marker(name, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        # Under the lock, so a waiting `begin` sees the marker gone and retries.
        os.unlink(name, dir_fd=dir_fd)
    finally:
        os.close(fd)
    return True


def _try_unlink_stray(
    rel: tuple[str, ...],
    name: str,
    st: os.stat_result,
    dir_fd: int,
    onerror: Callable[[OSError], None],
) -> bool:
    """`_unlink_stray`, reporting a stray that has to stay. A vanished one raises."""
    try:
        return _unlink_stray(rel, name, st, dir_fd)
    except FileNotFoundError:
        raise
    except OSError as exc:
        onerror(exc)
        return False


@dataclass
class _DiskUse:
    """Bytes some files take on disk, a file with several links counted once."""

    single: int = 0
    linked: dict[tuple[int, int], int] = field(default_factory=dict)

    def add(self, st: os.stat_result) -> None:
        # Not `st_size`, which a sparse file sets without using the disk.
        size = st.st_blocks * 512
        if st.st_nlink == 1:
            self.single += size
        else:
            self.linked[st.st_dev, st.st_ino] = size

    def merge(self, other: _DiskUse) -> None:
        self.single += other.single
        self.linked |= other.linked

    def beside(self, objects: Iterable[_Object]) -> int:
        """Return the total without the files that are links to one of `objects`."""
        counted = {o.inode for o in objects} if self.linked else set()
        return self.single + sum(
            size for inode, size in self.linked.items() if inode not in counted
        )


@dataclass
class _Tree:
    """What the walk saw below one `index/<key>` directory."""

    newest: float = 0.0
    files: int = 0
    use: _DiskUse = field(default_factory=_DiskUse)

    def add(self, st: os.stat_result) -> None:
        self.newest = max(self.newest, st.st_ctime)
        if not stat.S_ISDIR(st.st_mode):
            self.files += 1
            self.use.add(st)


def _remove_entry(name: str, dir_fd: int, onerror: Callable[[OSError], None]) -> bool:
    """Remove the cache entry tree `name`, returning whether it left its key.

    It is renamed away first, as a tree that lost some pointers still reads as a
    complete entry. What cannot be deleted then stays for a later pass.
    """
    trash = name
    if not name.startswith(TRASH_PREFIX):
        trash = f"{TRASH_PREFIX}{uuid.uuid4().hex}"
        try:
            os.rename(name, trash, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        except OSError as exc:
            onerror(exc)
            return False
    checkpoint("runner.sitesweep.entry_renamed")
    try:
        for stack, fd in walk(trash, onerror, dir_fd=dir_fd):
            for child in stack[-1].names:
                try:
                    st = os.stat(child, dir_fd=fd, follow_symlinks=False)
                    if stat.S_ISDIR(st.st_mode):
                        os.rmdir(child, dir_fd=fd)
                    else:
                        os.unlink(child, dir_fd=fd)
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    onerror(exc)
        os.rmdir(trash, dir_fd=dir_fd)
    except OSError as exc:
        onerror(exc)
    return True


@dataclass
class _StrayPass:
    """One pass deleting the strays whose ctime is older than `older_than` seconds.

    Stops deleting files once `excess` bytes are free, which takes a file's last link.
    A live job's storage is only counted. A directory below the top level goes when
    this emptied it, or when it is empty and as old. A tree in `index/` goes whole or
    not at all, by its newest ctime.
    """

    tier_root: Path
    live_jobs: Collection[str]
    older_than: float | None
    now: float
    excess: float = math.inf
    deleted: int = 0
    kept: _DiskUse = field(default_factory=_DiskUse)
    failed: list[OSError] = field(default_factory=list)
    trees: defaultdict[str, _Tree] = field(default_factory=lambda: defaultdict(_Tree))

    def run(self) -> tuple[int, _DiskUse]:
        """Return the files deleted and the disk use of those left."""
        top = os.path.realpath(self.tier_root)
        try:
            for stack, dir_fd in walk(top, self.failed.append):
                here = stack[-1]
                # No rule below looks deeper, and a guest sets the depth.
                rel = tuple(d.name for d in stack[1:4])
                for name in here.names:
                    try:
                        self._visit(here, rel, name, dir_fd)
                    except FileNotFoundError:
                        continue
                    except OSError as exc:
                        self.failed.append(exc)
        except FileNotFoundError:
            pass
        except OSError as exc:
            self.failed.append(exc)
        if self.failed:
            logger.warning(
                "Sweep: %d stray paths in tier %s could not be read or removed"
                " (first: %s)",
                len(self.failed),
                self.tier_root,
                self.failed[0],
            )
        return self.deleted, self.kept

    def _old(self, ctime: float) -> bool:
        return self.older_than is not None and self.now - ctime > self.older_than

    def _visit(self, here: Dir, rel: tuple[str, ...], name: str, dir_fd: int) -> None:
        child = (*rel, name)
        st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        is_dir = stat.S_ISDIR(st.st_mode)
        if child[0] == _INDEX_SUBDIR and len(child) > 2:  # noqa: PLR2004
            self.trees[child[1]].add(st)
            return
        if is_dir and rel == (_INDEX_SUBDIR,):
            self._entry(name, st, dir_fd)
            return
        live = (
            len(child) > 1 and child[0] == STORAGE_SUBDIR and child[1] in self.live_jobs
        )
        if is_dir:
            emptying = name in here.emptied or self._old(st.st_ctime)
            if emptying and not live and _removable(child):
                with contextlib.suppress(OSError):
                    os.rmdir(name, dir_fd=dir_fd)
                    here.changed = True
        elif _is_stray(self.tier_root, rel, name, st):
            self._file(here, rel, name, st, dir_fd, live=live)

    def _entry(self, name: str, st: os.stat_result, dir_fd: int) -> None:
        """Handle the cache entry tree `name`, once the walk has seen all of it."""
        tree = self.trees.pop(name, _Tree())
        tree.add(st)
        # Under a trash name it is no entry, only unfinished work.
        going = name.startswith(TRASH_PREFIX) or (
            self.excess > 0 and self._old(tree.newest)
        )
        if going and _remove_entry(name, dir_fd, self.failed.append):
            self.deleted += tree.files
            self.excess -= tree.use.single
        else:
            self.kept.merge(tree.use)

    def _file(
        self,
        here: Dir,
        rel: tuple[str, ...],
        name: str,
        st: os.stat_result,
        dir_fd: int,
        *,
        live: bool,
    ) -> None:
        if live or self.excess <= 0 or not self._old(st.st_ctime):
            self.kept.add(st)
            return
        checkpoint("runner.sitesweep.stray_deleting")
        if not _try_unlink_stray(rel, name, st, dir_fd, self.failed.append):
            self.kept.add(st)
            return
        self.deleted += 1
        if st.st_nlink == 1:
            self.excess -= st.st_blocks * 512
        here.changed = True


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


def sweep(  # noqa: PLR0913
    tier_root: Path,
    *,
    cap_bytes: int | None,
    idle_days: float | None,
    protect: Collection[str],
    now: float | None = None,
    started: float | None = None,
    rescan: Callable[[], Collection[str]] | None = None,
    live_jobs: Collection[str] = (),
) -> SweepResult:
    """Delete idle tier objects, then the least recently used until under the cap.

    Every other file or symlink in the tier is a stray, which goes once idle, counts
    towards the cap, and over the cap one older than a day goes before any object.
    `storage/<job id>` of a job in `live_jobs` is never touched.

    An object in `protect` or held by a `Fill` claim is never deleted, even when that
    leaves the tier over the cap. `None` disables a limit.

    `now` is the idle clock. `started` is when the pass began, before `protect` was
    computed, and an object used since `started - TOUCH_INTERVAL_S` is kept. It
    defaults to `now`. `rescan` re-reads the digests the pending proposals name once
    the victims are chosen, and what it names is dropped from them.
    """
    now = time.time() if now is None else now
    started = now if started is None else started
    result = SweepResult()
    idle_s = None if idle_days is None else idle_days * DAY_S
    result.strays_deleted, strays = _StrayPass(
        tier_root, live_jobs, older_than=idle_s, now=now
    ).run()
    objects = sorted(_objects(tier_root, now), key=lambda o: o.last_use)
    object_bytes = sum(o.size for o in objects)
    stray_bytes = strays.beside(objects)
    if cap_bytes is not None and object_bytes + stray_bytes > cap_bytes:
        more, strays = _StrayPass(
            tier_root,
            live_jobs,
            older_than=DAY_S,
            now=now,
            excess=object_bytes + stray_bytes - cap_bytes,
        ).run()
        result.strays_deleted += more
        stray_bytes = strays.beside(objects)
    total = object_bytes + stray_bytes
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
    gone, total = evict(candidates, lambda o: _delete(tier_root, o, started, now))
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


class _ProposalError(ValueError):
    """A proposal that cannot be read or has the wrong shape."""


def _proposal_digests(control_dir: Path) -> set[str]:
    """Return every hash the proposal in `control_dir` names, none without one."""
    try:
        data = read_capped(control_dir / PROPOSAL_FILE, PROPOSAL_MAX_BYTES)
        # Each value but the first follows one of these, so this bounds them unparsed.
        if sum(data.count(c) for c in (b",", b"[", b"{")) > _PROPOSAL_MAX_VALUES:
            msg = f"proposal holds over {_PROPOSAL_MAX_VALUES} values"
            raise _ProposalError(msg)
        # `propose` writes ASCII, which also keeps the text at one byte a character.
        document = json.loads(data.decode("ascii"))
    except FileNotFoundError:
        return set()
    except (OSError, ValueError, RecursionError) as exc:
        msg = f"unreadable proposal: {exc}"
        raise _ProposalError(msg) from exc
    if not isinstance(document, dict):
        msg = "proposal is not an object"
        raise _ProposalError(msg)
    digests: set[str] = set()
    for key in ("files", "blobs"):
        entries = document.get(key, [])
        if not isinstance(entries, list) or len(entries) > PROPOSAL_MAX_ENTRIES:
            msg = f"proposal {key!r} is not a list within the entry limit"
            raise _ProposalError(msg)
        for entry in entries:
            digest = entry.get("hash") if isinstance(entry, dict) else None
            if not isinstance(digest, str) or not is_digest(digest):
                msg = f"proposal {key!r} holds an entry without a digest"
                raise _ProposalError(msg)
            digests.add(digest)
    return digests


def _linked_digests(workdir: Path, onerror: Callable[[OSError], None]) -> set[str]:
    """Return the digests of the tier objects linked from `workdir`.

    Each directory or link that cannot be read goes to `onerror`.
    """
    digests: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(
        workdir, followlinks=False, onerror=onerror
    ):
        for name in (*dirnames, *filenames):
            try:
                target = raw_link_target(Path(dirpath, name))
            except OSError as exc:
                onerror(exc)
                continue
            if target is not None and (digest := _link_digest(target)):
                digests.add(digest)
    return digests


def _readable_links(workdir: Path) -> set[str]:
    failed: list[OSError] = []

    def note(error: OSError) -> None:
        # A workdir that is gone links nothing.
        if not isinstance(error, FileNotFoundError):
            failed.append(error)

    digests = _linked_digests(workdir, note)
    if failed:
        logger.warning(
            "Sweep: %d unreadable paths in workdir %s, links behind them unprotected"
            " (first: %s)",
            len(failed),
            workdir,
            failed[0],
        )
    return digests


def protected_digests(
    workdirs: Iterable[Path],
    live: Collection[Path],
    *,
    job_ids: Collection[str] | None = None,
) -> set[str]:
    """Collect the digests the sweep must keep, workdir by workdir.

    These are the tier objects linked from a workdir in `live`, and every hash an
    undelivered proposal names. With `job_ids`, only the proposals of those runs
    count. A workdir whose run state cannot be read keeps what it links to.
    """
    live = set(live)
    digests: set[str] = set()
    for workdir in workdirs:
        link = workdir in live
        try:
            controls = control_dirs(workdir)
        except OSError:
            logger.warning(
                "Sweep: cannot list the runs of workdir %s", workdir, exc_info=True
            )
            controls, link = [], True
        for control in undelivered(controls):
            if job_ids is not None and control.name not in job_ids:
                continue
            try:
                digests |= _proposal_digests(control)
            except _ProposalError as exc:
                logger.warning("Sweep: workdir %s: %s", workdir, exc)
                link = True
        if link:
            digests |= _readable_links(workdir)
    return digests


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


def lock_hashes(workdirs: Iterable[Path]) -> set[str]:
    """Return the env hashes the locks name, skipping each that cannot be read."""
    hashes: set[str] = set()
    for workdir in workdirs:
        try:
            digest = lock_hash(workdir)
        except (EnvInstallError, OSError, ValueError):
            logger.warning(
                "Sweep: unreadable pixi lock in workdir %s", workdir, exc_info=True
            )
            continue
        if digest:
            hashes.add(digest)
    return hashes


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
    # `os.path.exists` reads a marker that cannot be reached as absent.
    return [c for c in controls if not os.path.exists(c / DELIVERED_FILE)]  # noqa: PTH110


def has_undelivered_proposal(workdir: Path) -> bool:
    """Whether a run in `workdir` left a proposal that was never delivered."""
    try:
        controls = undelivered(control_dirs(workdir))
        return any((c / PROPOSAL_FILE).exists() for c in controls)
    except OSError:
        return True


def hub_owned(directory: Path) -> bool:
    """Say whether the hub marked `directory` as its own.

    A sweep on another host that shares the volume then leaves it to the hub sweep.
    """
    return (directory / HUB_OWNED_MARKER).exists()


def mark_hub_owned(directory: Path) -> None:
    """Mark `directory` as the hub's."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / HUB_OWNED_MARKER).touch()


def _exited(control: Path) -> bool:
    """Whether the run left a readable, non-empty exit file."""
    try:
        return bool(read_capped(control / EXIT_FILE, _EXIT_MAX_BYTES).strip())
    except (OSError, RefusedFileError):
        return False


def has_live_run(workdir: Path) -> bool:
    """Say whether a run in `workdir` has no exit file yet.

    A run that died without writing one counts as live, so the sweep errs on
    keeping its workdir.
    """
    try:
        controls = control_dirs(workdir)
    except OSError:
        return True
    return not all(_exited(c) for c in controls)


def _active_since(control: Path, since: float) -> bool:
    """Whether the control dir or an entry in it changed at or after `since`.

    By ctime, as a run can write any mtime.
    """
    entries = [control]
    with contextlib.suppress(OSError):
        entries += control.iterdir()
    for entry in entries:
        with contextlib.suppress(OSError):
            if entry.lstat().st_ctime >= since:
                return True
    return False


def live_job_ids(
    workdirs: Iterable[Path], *, active_since: float = -math.inf
) -> set[str]:
    """Return the job ids of the runs under `workdirs` that have no exit file yet.

    A control dir with no change after `active_since` is left out, since a run can
    make one that never gets an exit file.
    """
    ids: set[str] = set()
    for workdir in workdirs:
        try:
            controls = control_dirs(workdir)
        except OSError:
            logger.warning(
                "Sweep: cannot list the runs of workdir %s", workdir, exc_info=True
            )
            continue
        ids.update(
            c.name
            for c in controls
            if not _exited(c) and _active_since(c, active_since)
        )
    return ids
