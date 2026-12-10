"""The exec host's own sweep: its tier, its pixi envs and its idle workdirs."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from runner.errors import EnvInstallError
from runner.pixi import lock_hash
from runner.sitesweep import (
    control_dirs,
    has_live_run,
    has_undelivered_proposal,
    hub_owned,
    live_digests,
    prune_envs,
    prune_workdirs,
    sweep,
    undelivered,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from runner.config import RunnerConfig
    from runner.exechost.settings import ExecHostSettings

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
    if control_dirs(child):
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
    covers it, so it is left alone here, and so are the envs of a hub-owned root.
    A fact that cannot be read leaves its object alone.
    """
    root = Path(settings.projects_root)
    try:
        children = sorted(p for p in root.iterdir() if p.is_dir())
    except OSError:
        return HostSweepResult()
    workdirs = {c: _app_workdirs(c) for c in children}
    # A child with no run control dir was never a workdir of this host: keep it.
    live = [
        c
        for c in children
        if c.name.startswith(".")
        or not workdirs[c]
        or any(has_live_run(w) or has_undelivered_proposal(w) for w in workdirs[c])
    ]
    removed = (
        []
        if hub_owned(root)
        else prune_workdirs(root, live, settings.idle_days, None, now)
    )
    survivors = [w for c, ws in workdirs.items() if c.name not in removed for w in ws]

    objects = 0
    controls = [c for w in survivors for c in undelivered(control_dirs(w))]
    protected_dirs = [w for w in survivors if has_live_run(w)]
    try:
        protect = live_digests(protected_dirs, controls)
    except ValueError:
        logger.warning("Exec-host sweep: unreadable proposal, tier left alone")
    else:
        tier = Path(config.site_tier) if config.site_tier else None
        cap = settings.cache_quota_mib * MIB if settings.cache_quota_mib else None
        objects = (
            0
            if tier is None or hub_owned(tier.parent)
            else len(
                sweep(
                    tier,
                    cap_bytes=cap,
                    idle_days=settings.idle_days,
                    protect=protect,
                    now=now,
                ).deleted
            )
        )

    envs = 0
    keep: set[str] = set()
    if hub_owned(root):
        # Hub projects without runs add no lock hash here, so their envs would go.
        return HostSweepResult(len(removed), objects, envs)
    try:
        for workdir in survivors:
            if digest := lock_hash(workdir):
                keep.add(digest)
    except (EnvInstallError, OSError, ValueError):
        logger.warning("Exec-host sweep: unreadable pixi lock, envs left alone")
    else:
        if config.pixi is not None:
            envs = len(
                prune_envs(Path(config.pixi.envs_dir), keep, settings.idle_days, now)
            )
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
) -> AsyncIterator[None]:
    """Run `sweep_loop` for the body's duration."""
    task = asyncio.create_task(sweep_loop(settings, config))
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
