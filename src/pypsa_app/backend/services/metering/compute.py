"""Run compute samples as ledger rows."""

import logging
from decimal import Decimal

from sqlalchemy.orm import Session

from pypsa_app.backend.models import ComputeBackendRow, Meter, Run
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
    """Write the new part of each cumulative sample of `run`, the rows written.

    The backend's kind picks the meter and resource, the central price table the
    price. The caller commits.
    """
    # Read up front, a rolled back savepoint may expire `run` midway.
    run_id, user_id, project_id = run.id, run.user_id, run.project_id
    if user_id is None:
        if samples:
            logger.warning("run %s has no user, its usage is not metered", run_id)
        return 0
    spec = meter_spec(run.backend)
    price = prices.unit_price(spec.meter, spec.resource)
    written = 0
    for sample in samples:
        entry = record_sample(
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
            watermark=Decimal(str(sample.watermark)),
        )
        written += entry is not None
    return written
