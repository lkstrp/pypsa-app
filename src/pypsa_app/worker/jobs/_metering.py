"""Metering a run: usage samples, wallet enforcement and the meter hand-over."""

from __future__ import annotations

import dataclasses
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import Run
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.metering.compute import meter_spec, record_run_samples
from pypsa_app.backend.services.runs.budget import SoftWarning, enforce_wallet
from pypsa_app.backend.services.runs.compute.kinds.base import UsageSource
from pypsa_app.backend.settings import settings
from pypsa_app.worker.jobs._stopping import _stamp_stop
from runner import UsageSample

if TYPE_CHECKING:
    import uuid
    from datetime import datetime

    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.runs.compute import ComputeBackend
    from pypsa_app.worker.jobs._runspec import RunSpec
    from pypsa_app.worker.timing import Timing

logger = logging.getLogger(__name__)


def _usage_interval(run: Run, timing: Timing) -> float:
    """Return the usage poll interval, longer for a slow-usage kind like Slurm."""
    if meter_spec(run.backend).slow_usage:
        return timing.slow_usage_interval
    return timing.usage_interval


@dataclass
class _MeterState:
    """What one supervision remembers between meters."""

    last_usage: float | None = None
    soft_warning: SoftWarning = dataclasses.field(default_factory=SoftWarning)


def vm_usage(run: Run, now: datetime) -> list[UsageSample]:
    """Return the run VM's cumulative core-seconds over the row's span.

    Empty without one.

    A run already active at the upgrade that added the span has none, since adoption
    never launches, so it stays unbilled until it ends. There is no fallback.
    """
    if run.vm_cpus is None or run.launched_at is None:
        return []
    end = min(run.stopped_at or now, now)
    seconds = max(0.0, (end - run.launched_at).total_seconds())
    return [
        UsageSample(
            job_id="vm",
            unit="core_second",
            quantity=run.vm_cpus * seconds,
            watermark=seconds,
        )
    ]


async def _meter_tick(
    db: Session,
    run: Run,
    backend: ComputeBackend,
    spec: RunSpec,
    timing: Timing,
    meter: _MeterState,
    *,
    exited: bool,
) -> None:
    """Stamp the stop of a run seen exited, then meter once per usage interval.

    Each metering first reloads the `live` settings, since a run can outlast a price
    or billing change by days.
    """
    if exited:
        _stamp_stop(db, run, timing)
    now = timing.monotonic()
    if meter.last_usage is not None and (
        now - meter.last_usage < _usage_interval(run, timing)
    ):
        return
    meter.last_usage = now
    user_id = run.user_id
    runtime_settings.reload(db)
    await _record_usage(db, run, backend, spec, timing=timing)
    db.commit()
    _enforce_wallet(db, spec.run_id, user_id, meter.soft_warning)


def _enforce_wallet(
    db: Session, run_id: uuid.UUID, user_id: uuid.UUID | None, warning: SoftWarning
) -> None:
    """Settle the user's runs once a committed sample overdraws a hard wallet.

    Does nothing when the run was deleted during the sample.
    """
    if not settings.billing.enabled or user_id is None:
        return
    if db.get(Run, run_id) is not None:
        enforce_wallet(db, user_id, warning)


async def _record_usage(
    db: Session,
    run: Run,
    backend: ComputeBackend,
    spec: RunSpec,
    *,
    timing: Timing,
    final: bool = False,
) -> bool:
    """Meter the job's cumulative usage into `db`.

    False when the backend could not report it, the error logged. A run deleted while
    the backend was asked counts as metered.

    Commits `db` before asking the backend, since a backend call under an open write
    makes every other SQLite writer wait for the cluster. The caller commits the
    samples.
    """
    if meter_spec(run.backend).usage_source is UsageSource.BACKEND:
        db.commit()
        samples: list[UsageSample] | None = None
        try:
            samples = await backend.usage(
                str(spec.run_id), str(spec.workdir), final=final
            )
        except Exception:
            logger.warning(
                "usage metering failed for run %s", spec.run_id, exc_info=True
            )
        current = db.get(Run, spec.run_id)
        if current is None:
            return True
        if samples is None:
            return False
        record_run_samples(db, current, samples)
    else:
        record_run_samples(db, run, vm_usage(run, timing.now()))
    return True


def _hand_over_meter(db: Session, run_id: uuid.UUID) -> None:
    """Open a `meter` job that retries the final sample until the backend reports it.

    The run settles terminal and nothing else meters it then. The caller commits.
    """
    queue.enqueue(db, "meter", run_id, group_key=f"run:{run_id}", wake=True)
    logger.warning("Run %s settles with its final usage sample missing", run_id)
