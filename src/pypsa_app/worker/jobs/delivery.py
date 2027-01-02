"""The `delivery` job entry: re-deliver a cluster run's undelivered results.

A snapshot or folder run whose delivery failed ends terminal with `delivery: pending`
and one of these jobs open. A failure exits failed and the worker holds the job back
by its backoff, until the results land or the backend reports there are none.
Closing the job queues the study run's `settle`, which `finalize` defers until the
run's networks reach the hub. Past the attempts cap delivery keeps retrying, but the
study run settles `infra-error` so the study does not wait on it.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from pypsa_app.backend.database import new_session
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.jobs.queue import TASK_ATTEMPTS_CAP
from pypsa_app.backend.models import (
    Run,
    RunDelivery,
    RunTransfer,
)
from pypsa_app.backend.services.networks.reconcile import settle_run_version
from pypsa_app.backend.services.runs.delivery import deliver_run
from pypsa_app.backend.services.study.settle import settle_undelivered
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.worker.jobs._runspec import _resolve_backend
from pypsa_app.worker.jobs.attempts import open_attempts

if TYPE_CHECKING:
    import uuid

    from pypsa_app.backend.services.runs.compute import DeliveryAnswer

logger = logging.getLogger(__name__)


async def _deliver(
    run_id: uuid.UUID, backend_id: uuid.UUID, project_id: uuid.UUID, workdir: str
) -> DeliveryAnswer:
    backend = _resolve_backend(backend_id, project_id)
    try:
        return await backend.deliver_results(str(run_id), workdir, late=True)
    finally:
        await backend.stop()


async def _deliver_folder(
    run_id: uuid.UUID, backend_id: uuid.UUID, project_id: uuid.UUID
) -> bool:
    backend = _resolve_backend(backend_id, project_id)
    try:
        return await deliver_run(run_id, backend)
    finally:
        await backend.stop()


def _settle(run_id: uuid.UUID) -> int:
    """Close the job once the workdir holds the run's snapshot, else stay open.

    A queued run holds the sync only once claimed, as this open job keeps an unclaimed
    one from starting, so waiting on it would block both.
    """
    if not settle_run_version(run_id, started_only=True):
        return queue.Outcome.FAILED
    return _close(run_id)


def _close(run_id: uuid.UUID) -> int:
    """Close the job and queue the study settlement `finalize` left to it."""
    with new_session() as db:
        run = db.get(Run, run_id)
        queue.mark_done(db, "delivery", run_id)
        if run is not None and run.study_id is not None:
            queue.enqueue(db, "settle", run_id, group_key=f"run:{run_id}", wake=True)
        db.commit()
    return queue.Outcome.SETTLED


def _folder_outcome(
    run_id: uuid.UUID, backend_id: uuid.UUID | None, project_id: uuid.UUID
) -> int:
    """Deliver a folder run through `backend_id`, which is None once delivered."""
    with new_session() as db:
        # A run cancelled without a worker may still be writing on the cluster.
        if queue.open_job(db, "stop", run_id) is not None:
            return queue.Outcome.FAILED
    if backend_id is not None and not asyncio.run(
        _deliver_folder(run_id, backend_id, project_id)
    ):
        return queue.Outcome.FAILED
    return _close(run_id)


def _outcome(run_id: uuid.UUID) -> int:
    with new_session() as db:
        run = db.get(Run, run_id)
        if run is None:
            queue.mark_done(db, "delivery", run_id)
            db.commit()
            return queue.Outcome.SETTLED
        delivery = run.delivery
        folder_run = run.transfer is RunTransfer.RSYNC
        backend_id = None
        project_id = run.project_id
        if delivery == RunDelivery.PENDING:
            if run.backend_id is None or run.project is None:
                # Nothing left to deliver from, so the delivery is as good as none.
                run.delivery = RunDelivery.NONE
                db.commit()
                return _close(run_id)
            backend_id = run.backend_id
            workdir = str(project_dir(run.project))
    if folder_run:
        return _folder_outcome(run_id, backend_id, project_id)
    if delivery == RunDelivery.PENDING:
        assert backend_id is not None  # noqa: S101 set above while pending
        state = asyncio.run(_deliver(run_id, backend_id, project_id, workdir))
        if state == "pending":
            return queue.Outcome.FAILED
        if state == "delivered":
            delivery = RunDelivery.DONE
        else:
            delivery = RunDelivery.NONE
            with new_session() as db:
                row = db.get(Run, run_id)
                if row is not None:
                    row.delivery = RunDelivery.NONE
                db.commit()
    # Also when an earlier attempt whose sync was held, or another path, delivered it.
    if delivery == RunDelivery.DONE:
        return _settle(run_id)
    return _close(run_id)


def _give_up_on_study(run_id: uuid.UUID, attempts: int) -> None:
    """Settle the study run `infra-error` while delivery keeps retrying."""
    with new_session() as db:
        settle_undelivered(db, run_id, attempts)
        db.commit()


def entry(run_id: uuid.UUID) -> int:
    """Deliver the run's results and close the job, returning settled or failed."""
    attempts = open_attempts("delivery", run_id)
    try:
        # Before delivery, so a child that dies mid-attempt still releases the study.
        if attempts > TASK_ATTEMPTS_CAP:
            _give_up_on_study(run_id, attempts)
        return _outcome(run_id)
    except Exception:
        logger.exception(
            "Delivering the results failed, the worker retries after its backoff",
            extra={"run_id": str(run_id)},
        )
        return queue.Outcome.FAILED
