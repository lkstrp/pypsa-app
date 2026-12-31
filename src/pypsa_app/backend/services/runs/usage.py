"""Sampling a run's compute usage into the ledger."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from starlette.concurrency import run_in_threadpool

from pypsa_app.backend.models import Run, utcnow
from pypsa_app.backend.services.metering.compute import meter_spec, record_run_samples
from pypsa_app.backend.services.runs.compute.kinds.base import UsageSource
from runner import UsageSample

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable
    from datetime import datetime

    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.runs.compute import ComputeBackend

logger = logging.getLogger(__name__)


def vm_usage(run: Run, now: datetime) -> list[UsageSample]:
    """Return the run VM's cumulative core-seconds over the row's span.

    Empty without one. A consumer keeps the highest total per job.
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
        )
    ]


async def sample_run(
    db: Session,
    run: Run,
    backend: ComputeBackend | None,
    workdir: str,
    *,
    now: Callable[[], datetime] = utcnow,
    final: bool = False,
    threaded: bool = False,
) -> bool:
    """Meter the run's cumulative usage into `db`.

    False when the backend could not report it, the error logged. A run deleted while
    the backend was asked counts as metered. A VM-metered run never asks `backend`,
    which may then be None.

    Commits `db` before asking the backend, since a backend call under an open write
    makes every other SQLite writer wait for the cluster. The caller commits the
    samples.

    `threaded` runs the database steps off the event loop, which then never waits on
    another writer's open entry. Without it the writes stay on the caller's thread.
    """

    async def step[T](work: Callable[[], T]) -> T:
        return await run_in_threadpool(work) if threaded else work()

    def open_sample() -> uuid.UUID | None:
        """Record a VM-metered run at once, else return the id to ask about."""
        if meter_spec(run.backend).usage_source is not UsageSource.BACKEND:
            record_run_samples(db, run, vm_usage(run, now()))
            return None
        # Read before the commit expires `run`.
        run_id = run.id
        db.commit()
        return run_id

    run_id = await step(open_sample)
    if run_id is None:
        return True
    samples: list[UsageSample] | None = None
    try:
        assert backend is not None  # noqa: S101 only a VM-metered run may lack one
        samples = await backend.usage(str(run_id), workdir, final=final)
    except Exception:
        logger.warning("usage metering failed for run %s", run_id, exc_info=True)

    def record() -> bool:
        current = db.get(Run, run_id)
        if current is None:
            return True
        if samples is None:
            return False
        record_run_samples(db, current, samples)
        return True

    return await step(record)
