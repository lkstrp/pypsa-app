"""The exec-call meter, one ledger row per tool call or dry run on the exec host."""

import logging
from decimal import Decimal

from pypsa_app.backend.models import Meter
from pypsa_app.backend.services.metering import prices
from pypsa_app.backend.services.metering.entries import (
    current_usage_context,
    write_entry,
)
from runner.calls import ExecResult

logger = logging.getLogger(__name__)


async def record_exec_call(
    job_class: str,
    result: ExecResult | None,
    call_id: str,
    *,
    elapsed: float,
    vm_cpus: int,
) -> None:
    """Write the call's VM core-seconds against the turn's user, never raising.

    A call that ended without a `result` is estimated as `elapsed` seconds on
    `vm_cpus`. A call without a usage context or without core-seconds writes nothing.
    """
    estimated = result is None
    if result is None:
        quantity = Decimal(str(elapsed)) * vm_cpus
    else:
        quantity = Decimal(str(result.vm_seconds)) * result.vm_cpus
    if quantity <= 0:
        return
    ctx = current_usage_context()
    if ctx is None:
        logger.warning("Exec call outside a usage context, not metered")
        return
    if estimated:
        logger.warning(
            "Exec call without a result, VM time estimated",
            extra={"call_id": call_id},
        )
    await write_entry(
        ctx,
        meter=Meter.EXEC,
        resource=job_class,
        unit="core_second",
        quantity=quantity,
        unit_price=prices.exec_unit_price(),
        source_kind="exec_call",
        source_id=call_id,
        detail={"estimated": True} if estimated else None,
    )
