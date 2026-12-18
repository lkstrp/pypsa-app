"""Outbox retention over the real engine, and the email kind's queue settings."""

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.database import db_now
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.jobs.outbox import FAILED_RETENTION, SENT_RETENTION, prune_outbox
from pypsa_app.backend.models import CallbackOutbox, Email, EmailTemplate, Job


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


def test_prune_removes_old_sent_and_old_failed_rows(engine_db: Session) -> None:
    sent = _email(engine_db, sent_at=SENT_RETENTION + timedelta(hours=1))
    failed = _email(engine_db, failed_at=FAILED_RETENTION + timedelta(hours=1))

    ids = {sent.id, failed.id}

    assert prune_outbox(engine_db, Email, "email") == 2
    engine_db.commit()

    assert not _ids(engine_db) & ids


def test_prune_keeps_fresh_sent_young_failed_and_unsent_rows(
    engine_db: Session,
) -> None:
    fresh = _email(engine_db, sent_at=timedelta(hours=1))
    young_failed = _email(engine_db, failed_at=timedelta(days=13))
    open_row = _email(engine_db)

    assert prune_outbox(engine_db, Email, "email") == 0

    assert _ids(engine_db) == {fresh.id, young_failed.id, open_row.id}


def test_prune_keeps_an_old_row_with_an_open_job(engine_db: Session) -> None:
    row = _email(engine_db, sent_at=SENT_RETENTION + timedelta(hours=1))
    engine_db.add(Job(kind="email", ref_id=row.id))
    engine_db.commit()

    assert prune_outbox(engine_db, Email, "email") == 0

    assert _ids(engine_db) == {row.id}


def test_prune_removes_an_old_row_whose_job_is_done(engine_db: Session) -> None:
    row = _email(engine_db, sent_at=SENT_RETENTION + timedelta(hours=1))
    engine_db.add(Job(kind="email", ref_id=row.id, done_at=db_now()))
    engine_db.commit()

    assert prune_outbox(engine_db, Email, "email") == 1


def test_email_backoff_starts_at_30s_and_stops_at_5h() -> None:
    assert queue.backoff("email", 1).total_seconds() == pytest.approx(30, rel=0.11)
    assert queue.backoff("email", 50).total_seconds() == pytest.approx(
        timedelta(hours=5).total_seconds(), rel=0.11
    )
    assert queue.EMAIL_ATTEMPTS_CAP == 12
    assert queue.LEASE["email"] == timedelta(seconds=60)


def test_prune_keys_callback_rows_on_the_callback_kind(engine_db: Session) -> None:
    old = db_now(-SENT_RETENTION - timedelta(hours=1))
    kept = CallbackOutbox(
        run_id=uuid.uuid4(), url="https://example.test/hook", payload={}, sent_at=old
    )
    gone = CallbackOutbox(
        run_id=uuid.uuid4(), url="https://example.test/hook", payload={}, sent_at=old
    )
    engine_db.add_all([kept, gone])
    engine_db.commit()
    queue.enqueue(engine_db, "callback", kept.id, group_key=None)
    engine_db.commit()

    assert prune_outbox(engine_db, CallbackOutbox, "callback") == 1
    engine_db.commit()

    engine_db.expire_all()
    assert set(engine_db.scalars(select(CallbackOutbox.id))) == {kept.id}
