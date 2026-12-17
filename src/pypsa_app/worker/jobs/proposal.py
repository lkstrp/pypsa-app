"""The `proposal` job entry: re-deliver a cluster run's undelivered proposal.

A store-mode run whose delivery failed ends terminal with `published: false` and one
of these jobs open. A failure exits failed and the worker holds the job back by its
backoff, until the cluster's proposal lands or the backend reports there is none.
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
from pypsa_app.backend.models import Run
from pypsa_app.backend.services.networks.reconcile import settle_run_version
from pypsa_app.backend.services.study.settle import settle_undelivered
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.worker.jobs._runspec import _resolve_backend
from pypsa_app.worker.jobs.attempts import open_attempts

if TYPE_CHECKING:
    import uuid

    from pypsa_app.backend.services.runs.compute import ProposalState

logger = logging.getLogger(__name__)


async def _deliver(
    run_id: uuid.UUID, backend_id: uuid.UUID, workdir: str
) -> ProposalState:
    backend = _resolve_backend(backend_id)
    try:
        return await backend.deliver_proposal(str(run_id), workdir)
    finally:
        await backend.stop()


def _settle(run_id: uuid.UUID) -> int:
    """Close the job once the workdir holds the run's snapshot, else stay open.

    A queued run holds the sync only once claimed: this open job keeps an unclaimed
    one from starting, so waiting on it would block both.
    """
    if not settle_run_version(run_id, started_only=True):
        return queue.Outcome.FAILED
    return _close(run_id)


def _close(run_id: uuid.UUID) -> int:
    """Close the job and queue the study settlement `finalize` left to it."""
    with new_session() as db:
        run = db.get(Run, run_id)
        queue.mark_done(db, "proposal", run_id)
        if run is not None and run.study_id is not None:
            queue.enqueue(db, "settle", run_id, group_key=f"run:{run_id}", wake=True)
        db.commit()
    return queue.Outcome.SETTLED


def _outcome(run_id: uuid.UUID) -> int:
    with new_session() as db:
        run = db.get(Run, run_id)
        if run is None:
            queue.mark_done(db, "proposal", run_id)
            db.commit()
            return queue.Outcome.SETTLED
        published = run.published
        if published is False:
            if run.backend_id is None or run.project is None:
                # Nothing left to deliver from, so the proposal is as good as none.
                run.published = None
                db.commit()
                return _close(run_id)
            backend_id = run.backend_id
            workdir = str(project_dir(run.project))
    if published is False:
        state = asyncio.run(_deliver(run_id, backend_id, workdir))
        if state == "pending":
            return queue.Outcome.FAILED
        if state == "delivered":
            published = True
        else:
            published = None
            with new_session() as db:
                row = db.get(Run, run_id)
                if row is not None:
                    row.published = None
                db.commit()
    # Also when an earlier attempt whose sync was held, or another path, delivered it.
    if published:
        return _settle(run_id)
    return _close(run_id)


def _give_up_on_study(run_id: uuid.UUID, attempts: int) -> None:
    """Settle the study run `infra-error` while delivery keeps retrying."""
    with new_session() as db:
        settle_undelivered(db, run_id, attempts)
        db.commit()


def entry(run_id: uuid.UUID) -> int:
    """Deliver the run's proposal and close the job, returning settled or failed."""
    attempts = open_attempts("proposal", run_id)
    try:
        # Before delivery, so a child that dies mid-attempt still releases the study.
        if attempts > TASK_ATTEMPTS_CAP:
            _give_up_on_study(run_id, attempts)
        return _outcome(run_id)
    except Exception:
        logger.exception(
            "Delivering the proposal failed, the worker retries after its backoff",
            extra={"run_id": str(run_id)},
        )
        return queue.Outcome.FAILED
