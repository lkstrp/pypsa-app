"""Retention for the callback outbox, whose rows a ``callback`` job settles."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import delete, exists, or_

from pypsa_app.backend.database import db_now
from pypsa_app.backend.models import CallbackOutbox, Job

if TYPE_CHECKING:
    from sqlalchemy.engine import CursorResult
    from sqlalchemy.orm import Session

CALLBACK_SENT_RETENTION = timedelta(days=1)
CALLBACK_FAILED_RETENTION = timedelta(days=14)


def prune_callbacks(db: Session) -> int:
    """Delete settled callback rows past their retention, keeping any with an open job.

    The caller commits.
    """
    open_job = exists().where(
        Job.kind == "callback",
        Job.ref_id == CallbackOutbox.id,
        Job.done_at.is_(None),
    )
    result = db.execute(
        delete(CallbackOutbox)
        .where(
            or_(
                CallbackOutbox.sent_at < db_now(-CALLBACK_SENT_RETENTION),
                CallbackOutbox.failed_at < db_now(-CALLBACK_FAILED_RETENTION),
            ),
            ~open_job,
        )
        .execution_options(synchronize_session=False)
    )
    return int(cast("CursorResult[Any]", result).rowcount)
