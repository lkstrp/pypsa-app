"""The `email` job: the in-loop runner that delivers one outbox email."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from pypsa_app.backend.database import new_session
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.jobs.liveness import current_instance_id
from pypsa_app.backend.services.accounts.email_outbox import deliver_email

if TYPE_CHECKING:
    import uuid

    from pypsa_app.backend.jobs.inloop import InLoopRunner, JobRef, JobSignals
    from pypsa_app.worker.jobs import Runtime


def _back_off(email_id: uuid.UUID) -> None:
    """Free this worker's claim on the open job and hold it back by its backoff."""
    with new_session() as db:
        job = queue.open_job(db, "email", email_id)
        if job is not None:
            queue.fail(db, job.id, current_instance_id())


async def run_email(job: JobRef, signals: JobSignals) -> None:
    """Deliver the email of a claimed ``email`` job, in-loop."""
    del signals
    if await asyncio.to_thread(deliver_email, job.ref_id):
        await asyncio.to_thread(_back_off, job.ref_id)


def entry(runtime: Runtime) -> InLoopRunner:
    """Return the `email` runner."""
    del runtime
    return run_email
