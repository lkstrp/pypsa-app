"""Outbox retention over the real engine, and the email kind's queue settings."""

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.database import db_now
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.jobs.outbox import prune_outbox
from pypsa_app.backend.models import Email, EmailTemplate, Job


def _email(db: Session, **stamps: object) -> Email:
    row = Email(template=EmailTemplate.ACCOUNT_APPROVED, ref_id=uuid.uuid4())
    db.add(row)
    db.flush()
    for name, age in stamps.items():
        setattr(row, name, db_now(-age))  # type: ignore[arg-type]
    db.commit()
    return row


def _ids(db: Session) -> set[uuid.UUID]:
    db.expire_all()
    return set(db.scalars(select(Email.id)))


def test_prune_drops_rows_past_their_retention_but_never_one_with_an_open_job(
    engine_db: Session,
) -> None:
    old = timedelta(days=1, hours=1)
    kept = {
        _email(engine_db).id,
        _email(engine_db, sent_at=timedelta(hours=23)).id,
        _email(engine_db, failed_at=timedelta(days=13)).id,
    }
    open_job = _email(engine_db, sent_at=old)
    done_job = _email(engine_db, sent_at=old)
    _email(engine_db, sent_at=old)
    _email(engine_db, failed_at=timedelta(days=14, hours=1))
    engine_db.add(Job(kind="email", ref_id=open_job.id))
    engine_db.add(Job(kind="email", ref_id=done_job.id, done_at=db_now()))
    engine_db.commit()

    assert prune_outbox(engine_db, Email, "email") == 3
    engine_db.commit()

    assert _ids(engine_db) == {*kept, open_job.id}


def test_email_backoff_starts_at_30s_and_stops_at_5h() -> None:
    assert queue.backoff("email", 1).total_seconds() == pytest.approx(30, rel=0.11)
    assert queue.backoff("email", 50).total_seconds() == pytest.approx(
        timedelta(hours=5).total_seconds(), rel=0.11
    )
    assert queue.EMAIL_ATTEMPTS_CAP == 12
    assert queue.LEASE["email"] == timedelta(seconds=60)
