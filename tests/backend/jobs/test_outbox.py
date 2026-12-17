"""The outbox retention prune over the real engine."""

import uuid
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.database import db_now
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.jobs.outbox import (
    CALLBACK_FAILED_RETENTION,
    CALLBACK_SENT_RETENTION,
    prune_callbacks,
)
from pypsa_app.backend.models import CallbackOutbox


def _row(db: Session, **values: object) -> uuid.UUID:
    row = CallbackOutbox(
        run_id=uuid.uuid4(), url="https://example.test/hook", payload={}, **values
    )
    db.add(row)
    db.commit()
    return row.id


def _prune(db: Session) -> int:
    n = prune_callbacks(db)
    db.commit()
    return n


def _ids(db: Session) -> set[uuid.UUID]:
    return set(db.scalars(select(CallbackOutbox.id)))


def test_sent_row_past_retention_is_deleted_and_younger_kept(
    engine_db: Session,
) -> None:
    old = _row(engine_db, sent_at=db_now(-CALLBACK_SENT_RETENTION - timedelta(hours=1)))
    young = _row(
        engine_db, sent_at=db_now(-CALLBACK_SENT_RETENTION + timedelta(hours=1))
    )

    assert _prune(engine_db) == 1
    assert _ids(engine_db) == {young}
    assert old not in _ids(engine_db)


def test_failed_row_past_retention_is_deleted_and_younger_kept(
    engine_db: Session,
) -> None:
    _row(engine_db, failed_at=db_now(-CALLBACK_FAILED_RETENTION - timedelta(hours=1)))
    young = _row(
        engine_db, failed_at=db_now(-CALLBACK_FAILED_RETENTION + timedelta(hours=1))
    )

    assert _prune(engine_db) == 1
    assert _ids(engine_db) == {young}


def test_pending_row_stays(engine_db: Session) -> None:
    pending = _row(engine_db)

    assert _prune(engine_db) == 0
    assert _ids(engine_db) == {pending}


def test_sent_row_with_an_open_job_stays(engine_db: Session) -> None:
    kept = _row(
        engine_db, sent_at=db_now(-CALLBACK_SENT_RETENTION - timedelta(hours=1))
    )
    queue.enqueue(engine_db, "callback", kept, group_key=None)
    engine_db.commit()

    assert _prune(engine_db) == 0
    assert _ids(engine_db) == {kept}
