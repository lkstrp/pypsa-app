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
from runner._errors import EnvInstallError
from runner._sitesweep import (
    control_dirs,
    has_live_run,
    has_undelivered_proposal,
    hub_owned,
    live_digests,
    pending_proposal_digests,
    prune_envs,
    prune_workdirs,
    sweep,
    undelivered,
)
from runner.pixi import lock_hash

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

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


def sweep_host(
    settings: ExecHostSettings, config: RunnerConfig, now: float | None = None
) -> HostSweepResult:
    """One pass: drop idle workdirs, trim the tier, prune unreferenced envs.

    Only a child holding run control dirs counts as a workdir. One with a live run
    or an undelivered proposal, and that proposal's blobs, are kept. A projects root
    or store dir the hub marked as its own is shared with the hub, whose sweep
    covers it, so it is left alone here, and so are the envs under a hub-owned root;
    a separate envs dir is pruned against the survivors' locks. A workdir a call is
    running in is skipped, and one that gained a run since the scan is kept.
    A fact that cannot be read leaves its object alone.
    """
    root = Path(settings.projects_root)
    try:
        children = sorted(p for p in root.iterdir() if p.is_dir())
    except OSError:
        return HostSweepResult()
    workdirs = {c: _app_workdirs(c) for c in children}
    owned = hub_owned(root)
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
        if owned
        else [
            w
            for c, ws in workdirs.items()
            if not c.name.startswith(".") and not c.is_symlink()
            for w in ws
            if w.resolve().is_relative_to(real_root)
        ]
    )
    removed = [
        root / r
        for r in prune_workdirs(
            root, busy, settings.idle_days, None, now, candidates=candidates
        )
    ]
    survivors = [
        w
        for ws in workdirs.values()
        for w in ws
        if not any(w == r or w.is_relative_to(r) for r in removed)
    ]

    objects = 0
    # Read before the liveness scan: a use after it stamps later than this, or is
    # throttled because its record is under an hour old.
    started = time.time() if now is None else now
    try:
        controls = [c for w in survivors for c in undelivered(control_dirs(w))]
        protected_dirs = [w for w in survivors if has_live_run(w)]
        protect = live_digests(protected_dirs, controls)
        checkpoint("runner.exechost.sweep.scanned")
        tier = Path(config.site_tier) if config.site_tier else None
        cap = settings.cache_quota_mib * MIB if settings.cache_quota_mib else None
        if tier is not None and not hub_owned(tier.parent):
            objects = len(
                sweep(
                    tier,
                    cap_bytes=cap,
                    idle_days=settings.idle_days,
                    protect=protect,
                    now=now,
                    started=started,
                    rescan=lambda: pending_proposal_digests(survivors),
                ).deleted
            )
    except (ValueError, OSError):
        logger.warning("Exec-host sweep: liveness unreadable, tier left alone")

    envs = 0
    keep: set[str] = set()
    envs_dir = Path(config.pixi.envs_dir) if config.pixi is not None else None
    if envs_dir is None or (
        owned and envs_dir.resolve().is_relative_to(root.resolve())
    ):
        # The hub's sweep prunes the envs under its root against its own projects,
        # whose lock hashes are not among the survivors here.
        return HostSweepResult(len(removed), objects, envs)
    try:
        for workdir in survivors:
            if digest := lock_hash(workdir):
                keep.add(digest)
    except (EnvInstallError, OSError, ValueError):
        logger.warning("Exec-host sweep: unreadable pixi lock, envs left alone")
    else:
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
