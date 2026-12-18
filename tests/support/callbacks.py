"""Outbox helpers for tests: the callback rows and jobs a settle wrote."""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.models import CallbackOutbox, Job


def outbox_for(db: Session, run_id: uuid.UUID) -> list[CallbackOutbox]:
    """Every callback outbox row written for the run, oldest first."""
    return list(
        db.scalars(
            select(CallbackOutbox)
            .where(CallbackOutbox.run_id == run_id)
            .order_by(CallbackOutbox.created_at)
        )
    )


def open_callback_jobs(db: Session, run_id: uuid.UUID) -> list[Job]:
    """The open ``callback`` jobs of the run's outbox rows."""
    ids = [row.id for row in outbox_for(db, run_id)]
    if not ids:
        return []
    return list(
        db.scalars(
            select(Job).where(
                Job.kind == "callback", Job.ref_id.in_(ids), Job.done_at.is_(None)
            )
        )
    )
