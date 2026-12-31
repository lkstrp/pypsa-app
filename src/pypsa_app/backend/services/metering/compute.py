"""Run compute samples as ledger rows."""

import logging
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.models import ComputeBackendRow, Meter, Project, Run
from pypsa_app.backend.services.metering import prices
from pypsa_app.backend.services.metering.ledger import record_sample
from pypsa_app.backend.services.runs.compute.kinds.base import MeterSpec, UsageSource
from pypsa_app.backend.services.runs.compute.kinds.registry import kind_for
from runner import UsageSample

logger = logging.getLogger(__name__)

EXEC_RESOURCE = "run"


def meter_spec(backend: ComputeBackendRow | None) -> MeterSpec:
    """Return how a run on `backend` is metered.

    Exec when it has none or its kind is gone.
    """
    kind = kind_for(backend.type) if backend is not None else None
    if backend is None or kind is None:
        return MeterSpec(Meter.EXEC, EXEC_RESOURCE, UsageSource.VM)
    return kind.meter(backend)


def record_run_samples(db: Session, run: Run, samples: list[UsageSample]) -> int:
    """Raise the entry of each sampled job of `run`, the number written or raised.

    The backend's kind picks the meter and resource, the central price table the
    price of a job seen first. The caller commits.
    """
    # Read up front, a rolled back savepoint may expire `run` midway.
    run_id, user_id, project_id = run.id, run.user_id, run.project_id
    if user_id is None:
        if samples:
            logger.warning("run %s has no user, its usage is not metered", run_id)
        return 0
    spec = meter_spec(run.backend)
    price = prices.unit_price(spec.meter, spec.resource)
    if samples and project_id is not None:
        # A raise does not lock the project, so a project delete could wait for the
        # raised entry while the insert of a new job waits for the project.
        db.execute(
            select(Project.id)
            .where(Project.id == project_id)
            .with_for_update(read=True, key_share=True)
        )
    written = 0
    # In one order, so two writers of the run cannot each hold the job the other needs.
    for sample in sorted(samples, key=lambda s: s.job_id):
        written += record_sample(
            db,
            user_id=user_id,
            project_id=project_id,
            meter=spec.meter,
            resource=spec.resource,
            unit=sample.unit,
            unit_price=price,
            source_kind="run",
            source_id=str(run_id),
            source_part=sample.job_id,
            quantity=Decimal(str(sample.quantity)),
        )
    return written
