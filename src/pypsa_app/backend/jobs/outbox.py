"""Retention of outbox rows, shared by every table that carries ``DeliveryState``."""

from datetime import timedelta
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import Delete, and_, delete, exists, or_
from sqlalchemy.orm import Session

from pypsa_app.backend.database import db_now
from pypsa_app.backend.models import DeliveryState, Job
from pypsa_app.backend.settings import JobKind

if TYPE_CHECKING:
    from sqlalchemy.engine import CursorResult

SENT_RETENTION = timedelta(days=1)
FAILED_RETENTION = timedelta(days=14)


def prune_outbox(db: Session, model: type[DeliveryState], kind: JobKind) -> int:
    """Delete rows sent or failed past their retention, never one with an open job.

    The caller commits.
    """
    stmt: Delete = delete(model).where(
        or_(
            model.sent_at < db_now(-SENT_RETENTION),
            model.failed_at < db_now(-FAILED_RETENTION),
        ),
        ~exists().where(
            and_(Job.kind == kind, Job.ref_id == model.id, Job.done_at.is_(None))
        ),
    )
    result = db.execute(stmt.execution_options(synchronize_session=False))
    return int(cast("CursorResult[Any]", result).rowcount)
