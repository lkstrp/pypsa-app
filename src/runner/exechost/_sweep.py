"""The exec host's own sweep: its tier, its pixi envs and its idle workdirs."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from runner._checkpoint import checkpoint
from runner._sitesweep import (
    DAY_S,
    control_dirs,
    has_live_run,
    has_undelivered_proposal,
    hub_owned,
    live_job_ids,
    lock_hashes,
    protected_digests,
    prune_envs,
    prune_workdirs,
    sweep,
)
from runner._views import sweep_views

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Generator

    from runner._config import RunnerConfig
    from runner.exechost._settings import ExecHostSettings

logger = logging.getLogger(__name__)

SWEEP_INTERVAL_S = 3600.0
MIB = 1024 * 1024
# A workdir may sit this many levels below a child of the projects root.
_NEST = 2


@dataclass(frozen=True)
class HostSweepResult:
    workdirs_removed: int = 0
    objects_deleted: int = 0
    envs_removed: int = 0


def _app_workdirs(child: Path, depth: int = _NEST) -> list[Path]:
    """`child` and the directories below it, to `depth`, that hold run control dirs."""
    found: list[Path] = []
    try:
        has_runs = bool(control_dirs(child))
    except OSError:
        # Unreadable: treat it as a workdir so the sweep keeps it.
        has_runs = True
    if has_runs:
        found.append(child)
    if depth:
        try:
            subdirs = [p for p in child.iterdir() if p.is_dir() and not p.is_symlink()]
        except OSError:
            subdirs = []
        for sub in subdirs:
            found += _app_workdirs(sub, depth - 1)
    return found


def _children(root: Path) -> list[Path]:
    """Return the directories in `root`, skipping each that cannot be stat'ed."""
    children: list[Path] = []
    for child in sorted(root.iterdir()):
        try:
            if child.is_dir():
                children.append(child)
        except OSError:
            logger.warning(
                "Exec-host sweep: unreadable workdir %s", child, exc_info=True
            )
    return children


@contextlib.contextmanager
def _step(name: str) -> Generator[None]:
    """Log a failure in the body and carry on with the next step."""
    try:
        yield
    except Exception:
        logger.warning("Exec-host sweep: the %s step failed", name, exc_info=True)


def _drop_idle_workdirs(
    settings: ExecHostSettings,
    workdirs: dict[Path, list[Path]],
    now: float | None,
) -> list[Path]:
    """Remove the idle workdirs nothing keeps, returning them."""
    root = Path(settings.projects_root)
    # Only a workdir holding run controls is a candidate, so a sibling without
    # any, a dot-directory or a child with unreadable state is never removed.
    # A live or unreadable one is kept, and with it every directory above it.
    busy = [
        w
        for ws in workdirs.values()
        for w in ws
        if has_live_run(w) or has_undelivered_proposal(w)
    ]
    # A linked child still counts towards liveness, but nothing behind it, nor
    # anything resolving outside the root, is ever removed from here.
    real_root = root.resolve()
    candidates = (
        []
        if hub_owned(root)
        else [
            w
            for c, ws in workdirs.items()
            if not c.name.startswith(".") and not c.is_symlink()
            for w in ws
            if w.resolve().is_relative_to(real_root)
        ]
    )
    return [
        root / r
        for r in prune_workdirs(
            root, busy, settings.idle_days, None, now, candidates=candidates
        )
    ]


def _trim_tier(
    settings: ExecHostSettings,
    tier: Path,
    survivors: list[Path],
    now: float | None,
) -> int:
    """Evict tier objects no survivor needs, returning how many went."""
    # Read before the liveness scan: a use after it stamps later than this, or is
    # throttled because its record is under an hour old.
    started = time.time() if now is None else now
    live = [w for w in survivors if has_live_run(w)]
    protect = protected_digests(survivors, live)
    live_jobs = live_job_ids(
        survivors, active_since=started - settings.idle_days * DAY_S
    )
    checkpoint("runner.exechost.sweep.scanned")
    cap = settings.cache_quota_mib * MIB if settings.cache_quota_mib else None
    result = sweep(
        tier,
        cap_bytes=cap,
        idle_days=settings.idle_days,
        protect=protect,
        now=now,
        started=started,
        rescan=lambda: protected_digests(survivors, live=()),
        live_jobs=live_jobs,
    )
    return len(result.deleted)


def sweep_host(
    settings: ExecHostSettings, config: RunnerConfig, now: float | None = None
) -> HostSweepResult:
    """One pass: idle workdirs, then the tier, its views and unreferenced envs.

    Only a child holding run control dirs counts as a workdir. One with a live run
    or an undelivered proposal, and that proposal's blobs, are kept. A projects root
    or store dir the hub marked as its own is shared with the hub, whose sweep
    covers it, so it is left alone here, and so are the envs under a hub-owned root.
    A separate envs dir is pruned against the survivors' locks. A workdir a call is
    running in is skipped, and one that gained a run since the scan is kept.
    A file that cannot be read costs only its own workdir, and a failing step does
    not stop the next.
    """
    root = Path(settings.projects_root)
    try:
        children = _children(root)
    except OSError:
        return HostSweepResult()
    workdirs = {c: _app_workdirs(c) for c in children}

    removed: list[Path] = []
    with _step("workdirs"):
        removed = _drop_idle_workdirs(settings, workdirs, now)
    survivors = [
        w
        for ws in workdirs.values()
        for w in ws
        if not any(w == r or w.is_relative_to(r) for r in removed)
    ]

    tier = Path(config.site_tier) if config.site_tier else None
    objects = 0
    with _step("tier"):
        if tier is not None and not hub_owned(tier.parent):
            objects = _trim_tier(settings, tier, survivors, now)
    with _step("views"):
        if tier is not None and not hub_owned(tier.parent):
            sweep_views(tier.parent)

    envs = 0
    with _step("envs"):
        envs_dir = Path(config.pixi.envs_dir) if config.pixi is not None else None
        # The hub's sweep prunes the envs under its root against its own projects,
        # whose lock hashes are not among the survivors here.
        if envs_dir is not None and not (
            hub_owned(root) and envs_dir.resolve().is_relative_to(root.resolve())
        ):
            keep = lock_hashes(survivors)
            envs = len(prune_envs(envs_dir, keep, settings.idle_days, now))
    return HostSweepResult(len(removed), objects, envs)


async def sweep_loop(
    settings: ExecHostSettings,
    config: RunnerConfig,
    interval: float = SWEEP_INTERVAL_S,
) -> None:
    """Sweep every `interval` seconds, the first one an interval after start."""
    while True:
        await asyncio.sleep(interval)
        try:
            result = await asyncio.to_thread(sweep_host, settings, config)
        except Exception:
            logger.exception("Exec-host sweep failed")
        else:
            logger.info("Exec-host sweep: %s", result)


@contextlib.asynccontextmanager
async def running_sweep(
    settings: ExecHostSettings, config: RunnerConfig
) -> AsyncGenerator[None]:
    """Run `sweep_loop` for the body's duration."""
    task = asyncio.create_task(sweep_loop(settings, config))
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
