"""Scheduling decisions as pure functions.

They cover due-ness, the unchanged check, batch ids and the trials a schedule
resolves to.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from console.api.cron import next_fire, parse_cron

if TYPE_CHECKING:
    from console.evals.pins import Target
    from console.evals.report import BatchManifest
    from console.store.schedules import Schedule, Settings


def _utc(moment: datetime) -> datetime:
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment


def is_due(schedule: Schedule, last_queued: datetime | None, now: datetime) -> bool:
    """Return whether an enabled schedule is due.

    It is due once the first slot after its last start, or after its last edit
    if that is later, has passed.
    """
    if not schedule.enabled:
        return False
    baseline = _utc(datetime.fromisoformat(schedule.updated_at))
    if last_queued is not None:
        baseline = max(baseline, _utc(last_queued))
    try:
        return next_fire(parse_cron(schedule.schedule), baseline) <= _utc(now)
    except ValueError:
        return False


def unchanged(target: Target, last: BatchManifest | None) -> bool:
    """Return True when the target matches the last finished batch on all four pins."""
    if last is None:
        return False
    pairs = (
        (target.app_commit, last.app_commit),
        (target.assistant_models, last.assistant_models),
        (target.sim_model, last.sim_model),
        (target.judge_model, last.judge_model),
    )
    return all(now is not None and now == then for now, then in pairs)


def batch_id(schedule: Schedule, now: datetime) -> str:
    return f"s{schedule.id}-{_utc(now):%Y%m%dT%H%M%SZ}"


def trials_for(schedule: Schedule, settings: Settings) -> int:
    """Return the schedule's trials, else `k` from settings, else 1."""
    return schedule.trials or settings.k or 1
