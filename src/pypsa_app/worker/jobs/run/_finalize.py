"""Finalizing a run: converting outputs, delivering the proposal and storing the log."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from typing import TYPE_CHECKING, Literal

from pypsa_app.backend.database import new_session
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import Run, RunStatus, StudyRun
from pypsa_app.backend.services.networks.reconcile import reconcile, settle_run_version
from pypsa_app.backend.services.projects.publish import request_publish, store_run_log
from pypsa_app.backend.services.runs.callback import send_pending
from pypsa_app.backend.services.runs.status import transition
from pypsa_app.backend.services.store.verify_evidence import Evidence, workdir_evidence
from pypsa_app.backend.settings import settings
from pypsa_app.worker.jobs._metering import _hand_over_meter, _record_usage
from pypsa_app.worker.jobs._stopping import (
    WorkerStopping,
    _best_effort_cancel,
    _gate,
    _hand_over_stop,
    _stamp_stop,
    stop_deferred,
)
from pypsa_app.worker.jobs.run._outcome import _Ending, _Outcome

if TYPE_CHECKING:
    from pypsa_app.backend.services.runs.compute import ComputeBackend, ProposalState
    from pypsa_app.worker.jobs._runspec import RunSpec
    from pypsa_app.worker.timing import Timing

logger = logging.getLogger(__name__)


def _convert_outputs(spec: RunSpec) -> None:
    """Convert the network files the run left in the hub workdir before it settles.

    A failure is logged and settling goes on regardless.
    """
    try:
        # Detached before converting: no connection is held for minutes.
        with new_session() as db:
            run = db.get(Run, spec.run_id)
            if run is None:
                return
            project = run.project
            db.expunge_all()
        reconcile(project, run=run)
    except Exception:
        logger.warning(
            "Converting networks for run %s failed",
            spec.run_id,
            exc_info=True,
        )


def _workdir_evidence(spec: RunSpec) -> Evidence | None:
    """Return the verify evidence of a study run that wrote into the hub workdir.

    None for a run that is not a study run or when reading the workdir fails.

    Taken while the run job still holds the project, so no later run's files stand
    in for this one's.
    """
    try:
        # Detached before hashing: no connection is held while networks are read.
        with new_session() as db:
            study_run = db.get(StudyRun, spec.run_id)
            run = db.get(Run, spec.run_id)
            if study_run is None or run is None:
                return None
            project = run.project
            verify = list(study_run.verify or [])
            db.expunge_all()
        return workdir_evidence(project, verify)
    except Exception:
        logger.warning(
            "Recording verify evidence for run %s failed", spec.run_id, exc_info=True
        )
        return None


async def _deliver_proposal(
    spec: RunSpec, backend: ComputeBackend
) -> ProposalState | Literal["held"]:
    """Deliver the site's proposal and settle the hub's view of a delivered one.

    Any error reads as pending, so the `proposal` job retries it. A delivered proposal
    whose sync is held reads as held, so the `proposal` job settles it later.
    """
    try:
        state = await backend.deliver_proposal(str(spec.run_id), str(spec.workdir))
    except Exception:
        logger.warning(
            "Delivering run %s's proposal failed", spec.run_id, exc_info=True
        )
        return "pending"
    if state == "delivered":
        try:
            if not await asyncio.to_thread(settle_run_version, spec.run_id):
                return "held"
        except Exception:
            logger.warning(
                "Settling run %s's version failed", spec.run_id, exc_info=True
            )
    return state


async def finalize(
    spec: RunSpec, backend: ComputeBackend, outcome: _Outcome
) -> RunStatus | None:
    """Settle the run's outputs, then write the terminal and fire the callback.

    The one terminal writer of the run body, through a guarded `transition` so only the
    winner's callback fires. Returns the row's settled status, None if it vanished.

    Whenever `outcome.settle_outputs` is set the run stays RUNNING while its outputs
    settle: a store-mode run delivers its site's proposal, any other converts the
    networks in the hub workdir and, as a completed study run, records the verify
    evidence it left there.
    """
    proposal: ProposalState | Literal["held"] | None = None
    if outcome.settle_outputs and spec.store_mode:
        proposal = await _deliver_proposal(spec, backend)
    elif outcome.settle_outputs:
        await asyncio.to_thread(_convert_outputs, spec)
    evidence: Evidence | None = None
    if (
        outcome.settle_outputs
        and not spec.store_mode
        and outcome.status is RunStatus.COMPLETED
    ):
        evidence = await asyncio.to_thread(_workdir_evidence, spec)

    with stop_deferred():
        with new_session() as db:
            run = db.get(Run, spec.run_id)
            if run is None:
                return None
            if (
                evidence is not None
                and (study_run := db.get(StudyRun, spec.run_id)) is not None
            ):
                study_run.verify_evidence = evidence
            won = transition(
                db,
                spec.run_id,
                outcome.status,
                reason=outcome.reason,
                exit_code=outcome.exit_code,
                backfill_started=outcome.from_job,
                # A pending proposal or a held sync leaves the run's networks off the
                # hub, so the `proposal` job settles the study once they land.
                settle=proposal not in ("pending", "held"),
            )
            if (
                outcome.telemetry_missing is not None
                and run.status is not RunStatus.CANCELLED
            ):
                run.telemetry_missing = outcome.telemetry_missing
            # In the terminal's transaction, also when `won` is None as the workdir
            # changed all the same.
            if not spec.store_mode:
                request_publish(db, run.project_id, cause="run", run_id=spec.run_id)
            elif proposal in ("pending", "held"):
                if proposal == "pending":
                    run.published = False
                queue.enqueue(
                    db,
                    "proposal",
                    spec.run_id,
                    group_key=f"project:{run.project_id}",
                    wake=True,
                )
            db.commit()
            settled = run.status
            pending = won.callback if won else None
        send_pending(pending)
        _gate.settled = True
    if settings.store_bucket_enabled:
        await _store_log(spec)
    return settled


async def _store_log(spec: RunSpec) -> None:
    """Keep the console log in the bucket; a failure leaves the run as it is."""
    try:
        await asyncio.to_thread(store_run_log, spec.run_id)
    except Exception:
        logger.warning(
            "Run %s: storing its console log failed", spec.run_id, exc_info=True
        )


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
    if outcome.ending is not _Ending.SETTLE:
        return None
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
                sampled = await _record_usage(
                    db,
                    run,
                    backend,
                    spec,
                    timing=timing,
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
    return await finalize(spec, backend, outcome)
