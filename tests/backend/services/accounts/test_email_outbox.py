"""queue_email writes the outbox row and its job with the caller's transaction."""

from sqlalchemy.orm import Session

from pypsa_app.backend.models import EmailTemplate
from pypsa_app.backend.services.accounts.email_outbox import queue_email
from tests.support.mail import outbox
from tests.support.settings import settings_override


def _smtp(*, on: bool) -> None:
    settings_override(
        mode="server",
        auth={"smtp_host": "smtp.test" if on else None},
        app={"base_url": "http://app.test"},
    )


def test_writes_one_row_and_one_open_job_that_commit_together(
    engine_db: Session,
) -> None:
    _smtp(on=True)
    row = queue_email(engine_db, EmailTemplate.SIGNUP_ATTEMPT, recipient="a@b.test")
    assert row is not None
    engine_db.commit()

    emails, jobs = outbox(engine_db)
    assert [(e.id, e.template, e.recipient, e.ref_id) for e in emails] == [
        (row.id, EmailTemplate.SIGNUP_ATTEMPT, "a@b.test", None)
    ]
    assert emails[0].attempts == 0
    assert emails[0].created_at is not None
    assert [(j.ref_id, j.done_at, j.group_key) for j in jobs] == [(row.id, None, None)]


def test_writes_nothing_while_smtp_is_off(engine_db: Session) -> None:
    _smtp(on=False)

    assert queue_email(engine_db, EmailTemplate.ACCOUNT_APPROVED) is None
    engine_db.commit()

    assert outbox(engine_db) == ([], [])


def test_nothing_survives_the_callers_rollback(engine_db: Session) -> None:
    _smtp(on=True)
    queue_email(engine_db, EmailTemplate.ACCOUNT_APPROVED)
    engine_db.rollback()

    assert outbox(engine_db) == ([], [])
