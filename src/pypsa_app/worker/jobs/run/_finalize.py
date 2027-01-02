"""Finalizing a run: bringing its results home and storing the log."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from typing import TYPE_CHECKING

from pypsa_app.backend.database import new_session
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import Run, RunStatus
from pypsa_app.backend.services.runs import console
from pypsa_app.backend.services.runs.status import transition
from pypsa_app.backend.services.runs.usage import sample_run
from pypsa_app.worker.jobs._metering import _hand_over_meter
from pypsa_app.worker.jobs._runspec import follow_folder
from pypsa_app.worker.jobs._stopping import (
    WorkerStopping,
    _best_effort_cancel,
    _gate,
    _hand_over_stop,
    _stamp_stop,
    stop_deferred,
)
from pypsa_app.worker.jobs.run._outcome import _Ending, _Outcome
from pypsa_app.worker.jobs.run._transfers import Results, unit_of

if TYPE_CHECKING:
    from pypsa_app.backend.services.runs.compute import ComputeBackend
    from pypsa_app.worker.jobs._runspec import RunSpec
    from pypsa_app.worker.timing import Timing

logger = logging.getLogger(__name__)


async def finalize(
    spec: RunSpec, backend: ComputeBackend, outcome: _Outcome, timing: Timing
) -> RunStatus | None:
    """Settle the run's outputs, then write the terminal.

    The one terminal writer of the run body, through a guarded `transition` so only one
    writer wins. Returns the row's settled status, None if it vanished.

    Whenever `outcome.settle_outputs` is set the run stays RUNNING while its transfer
    brings the results home.
    """
    unit = unit_of(spec.transfer)
    results = Results()
    if outcome.settle_outputs:
        completed = outcome.status is RunStatus.COMPLETED
        results = await unit.bring_home(spec, backend, completed=completed)

    try:
        await asyncio.wait_for(
            asyncio.to_thread(console.flush_segment, spec.run_id),
            timeout=timing.segment_cut_timeout,
        )
    except Exception:
        logger.warning(
            "run %s final console segment failed", spec.run_id, exc_info=True
        )

    with stop_deferred():
        with new_session() as db:
            run = db.get(Run, spec.run_id)
            if run is None:
                return None
            transition(
                db,
                spec.run_id,
                outcome.status,
                reason=outcome.reason,
                exit_code=outcome.exit_code,
                backfill_started=outcome.from_job,
                # A pending proposal or a held sync leaves the run's networks off the
                # hub, so the `delivery` job settles the study once they land.
                settle=results.state == "settled",
            )
            if (
                outcome.telemetry_missing is not None
                and run.status is not RunStatus.CANCELLED
            ):
                run.telemetry_missing = outcome.telemetry_missing
            # In the terminal's transaction, also when the transition lost.
            unit.write_with_terminal(db, run, results)
            db.commit()
            settled = run.status
        _gate.settled = True
    return settled


async def _stop_only(spec: RunSpec, backend: ComputeBackend, timing: Timing) -> None:
    """Stop the job of a row that is settled or gone, and leave the rest alone."""
    stopped = await _best_effort_cancel(spec, backend)
    with stop_deferred(), new_session() as db:
        run = db.get(Run, spec.run_id)
        if run is None:
            return
        if stopped:
            _stamp_stop(db, run, timing)
        else:
            _hand_over_stop(db, spec.run_id)
        db.commit()


async def _epilogue(
    spec: RunSpec,
    backend: ComputeBackend,
    outcome: _Outcome,
    timing: Timing,
) -> RunStatus | None:
    """Carry out an ending: stop the job, settle outputs and write the terminal.

    The job is stopped only if needed.

    The stop runs before outputs settle since `ComputeBackend.cancel` blocks until the
    job is terminal.
    """
    if outcome.ending is _Ending.STOP_ONLY:
        await _stop_only(follow_folder(spec), backend, timing)
    if outcome.ending is not _Ending.SETTLE:
        return None
    spec = follow_folder(spec)
    stopped = not outcome.stop_job or await _best_effort_cancel(spec, backend)
    sampled = True
    # Before `finalize`, whose output settling and teardown outlive what the final
    # sample reads.
    with new_session() as db:
        run = db.get(Run, spec.run_id)
        if run is not None:
            # A failed cancel leaves the VM unconfirmed down, so the final sample
            # meters up to now without a cutoff an adopter could not move.
            if stopped:
                _stamp_stop(db, run, timing)
            try:
                sampled = await sample_run(
                    db,
                    run,
                    backend,
                    str(spec.workdir),
                    now=timing.now,
                    final=True,
                )
            except (WorkerStopping, asyncio.CancelledError):
                # SIGTERM surfaces as CancelledError, and a row settled elsewhere is
                # skipped on adoption, so the stop job must commit first.
                if not stopped:
                    db.rollback()
                    with stop_deferred():
                        _hand_over_stop(db, spec.run_id)
                        db.commit()
                raise
        if not stopped:
            _hand_over_stop(db, spec.run_id)
        elif not sampled:
            _hand_over_meter(db, spec.run_id)
        db.commit()
        if outcome.status is RunStatus.CANCELLED and outcome.reason is None:
            job = queue.open_job(db, "run", spec.run_id)
            if job is not None and job.cancel_reason is not None:
                outcome = replace(outcome, reason=job.cancel_reason)
    return await finalize(spec, backend, outcome, timing)
