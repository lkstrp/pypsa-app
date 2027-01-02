"""The hub's site sweep, a gated tick phase.

Trims the hub's tier by idle days and cap, leaving workdir links dangling for the lazy
fetch to refill, prunes views and the pixi envs no project's lock names. It never drops
a workdir: the hub's workdirs are the user's project trees. A file that cannot be read
costs only its own project.
"""

from __future__ import annotations

import contextlib
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from pypsa_app.backend.database import SweepLock, new_session
from pypsa_app.backend.models import (
    OPEN_STATUSES,
    AgentMessage,
    AgentSession,
    ComputeBackendRow,
    Project,
    Run,
    RunDelivery,
    StorePublishRequest,
)
from pypsa_app.backend.services.runs.backends_file import load_backends_file
from pypsa_app.backend.services.runs.compute.kinds.registry import kind_for
from pypsa_app.backend.services.runs.status import TERMINAL_STATUSES
from pypsa_app.backend.settings import current
from pypsa_app.backend.workdir.paths import (
    pixi_store_dir,
    project_dir,
    projects_dir,
    store_dir,
)
from pypsa_app.worker.pacing import SITE_SWEEP_STATE, paced_pass
from runner import (
    checkpoint,
    lock_hashes,
    mark_hub_owned,
    protected_digests,
    prune_envs,
    sweep,
    sweep_views,
)
from runner.pixi import PixiLayout
from runner.sitetier import tier_root

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable, Generator

    from pypsa_app.backend.services.runs.compute.kinds.base import BackendKind

logger = logging.getLogger(__name__)

# A run whose work is not settled or whose delivery is pending.
LIVE_RUN = Run.status.not_in(TERMINAL_STATUSES) | (Run.delivery == RunDelivery.PENDING)


@dataclass(frozen=True)
class SiteSweepResult:
    """What one pass did, empty when it was gated or lost the lock."""

    objects_deleted: int = 0
    envs_removed: int = 0
    z3_deleted: int = 0
    ran: bool = False


@dataclass(frozen=True)
class SitePlan:
    """What is live on the hub, read once per pass for every step to share.

    `project_dirs` names every project's dir, `workdirs` those that exist.
    """

    project_dirs: list[Path] = field(default_factory=list)
    workdirs: list[Path] = field(default_factory=list)
    live_workdirs: list[Path] = field(default_factory=list)
    live_runs: set[str] = field(default_factory=set)
    env_keep: set[str] = field(default_factory=set)


def _live_run_ids() -> set[str]:
    """Return the ids of the live runs, which name their control and storage dirs."""
    with new_session() as db:
        return {str(i) for i in db.scalars(select(Run.id).where(LIVE_RUN))}


def plan_sweep() -> SitePlan:
    """Return the hub's project workdirs and the envs their locks name.

    The workdirs are the ones a live run or turn holds.
    """
    with new_session() as db:
        projects = list(db.scalars(select(Project)))
        live_ids = set(db.scalars(select(Run.project_id).where(LIVE_RUN).distinct()))
        live_ids |= set(db.scalars(select(StorePublishRequest.project_id).distinct()))
        live_ids |= set(
            db.scalars(
                select(AgentSession.project_id)
                .join(AgentMessage, AgentMessage.session_id == AgentSession.id)
                .where(AgentMessage.status.in_(OPEN_STATUSES))
                .distinct()
            )
        )
        dirs = [(p.id, project_dir(p)) for p in projects]
    runs = _live_run_ids()
    workdirs: list[Path] = []
    for _id, d in dirs:
        try:
            if d.is_dir():
                workdirs.append(d)
        except OSError:
            logger.warning("Site sweep: unreadable workdir %s", d, exc_info=True)
    live = [d for pid, d in dirs if pid in live_ids and d in workdirs]
    keep = lock_hashes(workdirs)
    return SitePlan([d for _id, d in dirs], workdirs, live, runs, keep)


@contextlib.contextmanager
def _step(name: str) -> Generator[None]:
    """Log a failure in the body and carry on with the next step."""
    try:
        yield
    except Exception:
        logger.warning("Site sweep: the %s step failed", name, exc_info=True)


def _sweep_tier(plan: SitePlan, now: float | None, started: float) -> int:
    """Delete idle or over-cap objects from the hub tier.

    None a live workdir links or a live run's undelivered proposal names is deleted.
    Without a bucket nothing refills an object, so none is deleted.
    """
    settings = current()
    if not settings.store_bucket_enabled:
        return 0
    tier = Path(tier_root(str(store_dir())))
    result = sweep(
        tier,
        cap_bytes=settings.store.site_cap_bytes,
        idle_days=settings.store.site_idle_days,
        protect=protected_digests(
            plan.workdirs, plan.live_workdirs, job_ids=plan.live_runs
        ),
        now=now,
        started=started,
        # Read again, a run admitted after the plan may have proposed since.
        rescan=lambda: protected_digests(
            plan.workdirs, live=(), job_ids=_live_run_ids()
        ),
        live_jobs=plan.live_runs,
    )
    return len(result.deleted)


def _prune_envs(plan: SitePlan, now: float | None) -> int:
    envs = Path(PixiLayout.from_root(str(pixi_store_dir())).envs_dir)
    return len(prune_envs(envs, plan.env_keep, current().store.site_idle_days, now))


def _live_projects(backend_id: object) -> list[uuid.UUID]:
    """Return the ids of projects with a run on the backend.

    The run is not settled or its delivery is pending.
    """
    with new_session() as db:
        return list(
            db.scalars(
                select(Run.project_id)
                .where(Run.backend_id == backend_id, LIVE_RUN)
                .distinct()
            )
        )


def _remote_cache_backends() -> list[tuple[object, BackendKind, Any]]:
    """Each active row whose kind has a remote cache, with its kind and file spec.

    A row of an unknown kind or without a spec is skipped.
    """
    specs = {s.name: s for s in load_backends_file(current().backends_file_path)}
    selected: list[tuple[object, BackendKind, Any]] = []
    with new_session() as db:
        rows = db.scalars(
            select(ComputeBackendRow).where(ComputeBackendRow.is_active.is_(True))
        )
        for row in rows:
            kind = kind_for(row.type)
            if kind is None:
                logger.warning(
                    "Site sweep: backend %s has unknown kind %s", row.name, row.type
                )
                continue
            spec = specs.get(row.name)
            if kind.caps.remote_cache and isinstance(spec, kind.spec):
                selected.append((row.id, kind, spec))
    return selected


def _sweep_backends(plan: SitePlan, clock: Callable[[], float] = time.time) -> int:
    """Sweep each active remote-cache backend, a failure logged per backend.

    Every backend protects the live projects of all remote-cache backends, as two of
    them on one cluster share a cache. The clock is read before the live projects, so
    a run that links a blob after that read stamps later than the sweep's start.

    Returns the number of items deleted.
    """
    total = 0
    backends = _remote_cache_backends()
    for _backend_id, kind, spec in backends:
        try:
            now = int(clock())
            live: dict[uuid.UUID, None] = {}
            for other_id, _other_kind, _other in backends:
                live.update(dict.fromkeys(_live_projects(other_id)))
            deleted, skipped = kind.sweep(spec, list(live), plan, now)
        except Exception:
            logger.warning("Site sweep: backend %s failed", spec.name, exc_info=True)
            continue
        if skipped is not None:
            logger.warning("Site sweep: backend %s skipped: %s", spec.name, skipped)
            continue
        total += deleted
    return total


def mark_hub_dirs() -> None:
    """Mark the projects root and store dir as the hub's.

    So an exec host sharing the volumes leaves them to the hub sweep. Boot calls
    it ahead of any sweep.
    """
    mark_hub_owned(projects_dir())
    mark_hub_owned(store_dir())


def site_sweep(now: float | None = None) -> SiteSweepResult:
    """Run one pass at most every ``store.sweep_interval_seconds``.

    Each active remote-cache backend is swept after the hub's own disk, through its
    kind. `now` is the clock the hub's idle limits are read against, the current
    time when None.

    Marks the projects root and store dir as the hub's, so an exec host sharing the
    volumes leaves them to this sweep.
    """
    mark_hub_dirs()
    with paced_pass(
        SweepLock.SITE_SWEEP,
        SITE_SWEEP_STATE,
        current().store.sweep_interval_seconds,
    ) as go:
        if not go:
            return SiteSweepResult()
        # Read before the plan: a run admitted after it stamps later than this, or is
        # throttled because its record is under an hour old.
        started = time.time() if now is None else now
        plan = plan_sweep()
        checkpoint("worker.site_sweep.planned")
        objects = envs = z3 = 0
        with _step("tier"):
            objects = _sweep_tier(plan, now, started)
        with _step("views"):
            sweep_views(store_dir(), projects=plan.project_dirs, now=now)
        with _step("envs"):
            envs = _prune_envs(plan, now)
        with _step("backends"):
            z3 = _sweep_backends(plan)
    logger.info(
        "Site sweep: %d object(s) demoted, %d env(s) removed, %d z3 item(s) removed",
        objects,
        envs,
        z3,
    )
    return SiteSweepResult(objects, envs, z3, ran=True)


__all__ = ["SitePlan", "SiteSweepResult", "plan_sweep", "site_sweep"]
