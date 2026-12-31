"""Metering a run: usage samples, wallet enforcement and the meter hand-over."""

from __future__ import annotations

import dataclasses
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import Run
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.metering.compute import meter_spec
from pypsa_app.backend.services.runs.budget import SoftWarning, enforce_wallet
from pypsa_app.backend.services.runs.usage import sample_run
from pypsa_app.backend.settings import settings
from pypsa_app.worker.jobs._stopping import _stamp_stop

if TYPE_CHECKING:
    import uuid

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

    Each metering first reloads the `live` settings, since a run can outlast a
    billing change by days. A changed price reaches only jobs first seen after it.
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
    await sample_run(db, run, backend, str(spec.workdir), now=timing.now)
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


def _hand_over_meter(db: Session, run_id: uuid.UUID) -> None:
    """Open a `meter` job that retries the final sample until the backend reports it.

    The run settles terminal and nothing else meters it then. The caller commits.
    """
    queue.enqueue(db, "meter", run_id, group_key=f"run:{run_id}", wake=True)
    logger.warning("Run %s settles with its final usage sample missing", run_id)
