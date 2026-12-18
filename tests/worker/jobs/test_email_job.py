"""The ``email`` job: ``deliver_email`` and its in-loop runner, against a fake SMTP."""

from __future__ import annotations

import asyncio
import logging
import smtplib
import uuid
from datetime import timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from pypsa_app.backend.database import new_session
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.jobs.inloop import JobSignals
from pypsa_app.backend.jobs.liveness import current_instance_id
from pypsa_app.backend.jobs.queue import EMAIL_ATTEMPTS_CAP
from pypsa_app.backend.models import (
    Email,
    EmailTemplate,
    Job,
    PendingSignup,
    User,
    UserRole,
    UserStatus,
    utcnow,
)
from pypsa_app.backend.services.accounts import email as email_service
from pypsa_app.backend.services.accounts.email_outbox import (
    queue_admin_notice,
    queue_email,
)
from pypsa_app.backend.services.accounts.tokens import digest
from pypsa_app.worker.jobs.mail import run_email
from tests.support.settings import settings_override
from tests.support.users import add_user

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from tests.support.mail import FakeSmtp

PASSWORD = "s3cret-pw"

pytestmark = pytest.mark.usefixtures("db")


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    """Server mode with SMTP configured, applied on both database legs."""
    return {
        "mode": "server",
        "auth": {
            "smtp_host": "smtp.example.com",
            "smtp_from_address": "noreply@example.com",
            "smtp_password": PASSWORD,
        },
    }


def _pending(db: Session) -> PendingSignup:
    pending = PendingSignup(
        username="newbie",
        email="newbie@example.com",
        password_hash="x",
        token_hash=None,
        expires_at=utcnow() + timedelta(hours=1),
    )
    db.add(pending)
    db.flush()
    return pending


def _queued(
    template: EmailTemplate,
    *,
    ref_id: uuid.UUID | None = None,
    recipient: str | None = None,
) -> uuid.UUID:
    with new_session() as db:
        row = queue_email(db, template, ref_id=ref_id, recipient=recipient)
        assert row is not None
        db.commit()
        return row.id


def _verification() -> tuple[uuid.UUID, uuid.UUID]:
    with new_session() as db:
        pending = _pending(db)
        row = queue_email(db, EmailTemplate.VERIFICATION, ref_id=pending.id)
        assert row is not None
        db.commit()
        return row.id, pending.id


def _run(email_id: uuid.UUID, *, attempts: int = 1) -> None:
    """Claim the job as the worker would, then run the runner."""
    with new_session() as db:
        job = db.query(Job).filter_by(kind="email", ref_id=email_id, done_at=None).one()
        job.claimed_by = current_instance_id()
        job.attempts = attempts
        db.commit()
    signals = JobSignals(cancel=asyncio.Event(), stop=asyncio.Event())
    asyncio.run(run_email(SimpleNamespace(ref_id=email_id), signals))


def _state(email_id: uuid.UUID) -> tuple[Email, Job | None]:
    with new_session() as db:
        row = db.get_one(Email, email_id)
        job = queue.open_job(db, "email", email_id)
        db.expunge_all()
        return row, job


def test_success_sends_the_template_and_closes_the_job(
    smtp: FakeSmtp,
) -> None:
    email_id = _queued(EmailTemplate.SIGNUP_ATTEMPT, recipient="a@example.com")
    _run(email_id)
    row, job = _state(email_id)
    assert [m["To"] for m in smtp.sent] == ["a@example.com"]
    assert smtp.sent[0]["Subject"] == email_service.render_signup_attempt("a@x").subject
    assert row.sent_at is not None
    assert row.attempts == 1
    assert job is None


def test_verification_link_matches_the_stored_hash_and_retries_replace_it(
    smtp: FakeSmtp,
) -> None:
    email_id, pending_id = _verification()
    smtp.failure = OSError("down")
    _run(email_id)
    smtp.failure = None
    _run(email_id, attempts=2)
    assert len(smtp.sent) == 1
    with new_session() as db:
        pending = db.get_one(PendingSignup, pending_id)
        assert pending.token_hash == digest(smtp.token())
    assert pending.expires_at > utcnow() + timedelta(hours=23)


def test_a_second_run_mints_a_new_link_and_only_it_matches(
    smtp: FakeSmtp,
) -> None:
    email_id, pending_id = _verification()
    _run(email_id)
    first = smtp.token()
    # The same row sent again, as after a crash before the sent stamp.
    with new_session() as db:
        row = db.get_one(Email, email_id)
        row.sent_at = None
        queue.enqueue(db, "email", email_id, group_key=None)
        db.commit()
    _run(email_id)
    second = smtp.token()
    assert first != second
    with new_session() as db:
        pending = db.get_one(PendingSignup, pending_id)
        assert pending.token_hash == digest(second)
        assert pending.token_hash != digest(first)


@pytest.mark.parametrize(
    "exc",
    [
        OSError("connection refused"),
        smtplib.SMTPAuthenticationError(535, b"bad credentials"),
    ],
)
def test_a_failed_send_keeps_the_row_open_with_backoff(
    smtp: FakeSmtp, exc: Exception
) -> None:
    email_id = _queued(EmailTemplate.SIGNUP_ATTEMPT, recipient="a@example.com")
    smtp.failure = exc
    _run(email_id)
    row, job = _state(email_id)
    assert row.sent_at is None
    assert row.failed_at is None
    assert row.attempts == 1
    assert row.last_error
    assert job is not None
    assert job.claimed_by is None
    assert job.run_after > utcnow()


def test_last_error_is_scrubbed(smtp: FakeSmtp) -> None:
    email_id = _queued(EmailTemplate.SIGNUP_ATTEMPT, recipient="a@example.com")
    smtp.failure = OSError(f"login failed with {PASSWORD}")
    _run(email_id)
    row, _ = _state(email_id)
    assert row.last_error
    assert PASSWORD not in row.last_error


def test_a_missing_signup_fails_the_row(smtp: FakeSmtp) -> None:
    email_id = _queued(EmailTemplate.VERIFICATION, ref_id=uuid.uuid4())
    _run(email_id)
    row, job = _state(email_id)
    assert row.failed_at is not None
    assert row.last_error == "signup no longer pending"
    assert job is None
    assert smtp.sent == []


def test_an_expired_signup_fails_the_row(smtp: FakeSmtp) -> None:
    email_id, pending_id = _verification()
    with new_session() as db:
        db.get_one(PendingSignup, pending_id).expires_at = utcnow() - timedelta(
            minutes=1
        )
        db.commit()
    _run(email_id)
    row, job = _state(email_id)
    assert row.last_error == "signup no longer pending"
    assert job is None


def test_a_deleted_user_fails_the_row(smtp: FakeSmtp) -> None:
    email_id = _queued(EmailTemplate.ACCOUNT_APPROVED, ref_id=uuid.uuid4())
    _run(email_id)
    row, job = _state(email_id)
    assert row.failed_at is not None
    assert row.last_error == "user deleted"
    assert job is None


def test_an_approved_user_without_an_address_fails_the_row(
    smtp: FakeSmtp,
) -> None:
    with new_session() as db:
        user_id = add_user(db).id
    email_id = _queued(EmailTemplate.ACCOUNT_APPROVED, ref_id=user_id)
    _run(email_id)
    row, _ = _state(email_id)
    assert row.last_error == "user has no email"
    assert row.failed_at is not None


def test_account_approved_sends_to_the_user(smtp: FakeSmtp) -> None:
    with new_session() as db:
        user_id = add_user(db, email="u@example.com").id
    email_id = _queued(EmailTemplate.ACCOUNT_APPROVED, ref_id=user_id)
    _run(email_id)
    assert [m["To"] for m in smtp.sent] == ["u@example.com"]


def _admin_notices(*admins: str) -> list[uuid.UUID]:
    """A pending user and its queued notice rows, one per admin address."""
    with new_session() as db:
        for address in admins:
            add_user(db, role=UserRole.ADMIN, email=address)
        pending_id = add_user(db, status=UserStatus.PENDING).id
        ids = [row.id for row in queue_admin_notice(db, pending_id)]
        db.commit()
        return ids


def test_new_user_pending_sends_each_admin_its_own_copy(smtp: FakeSmtp) -> None:
    for email_id in _admin_notices("a1@example.com", "a2@example.com"):
        _run(email_id)
    assert sorted(m["To"] for m in smtp.sent) == ["a1@example.com", "a2@example.com"]


def test_a_refused_admin_retries_alone(smtp: FakeSmtp) -> None:
    first, second = _admin_notices("bad@example.com", "ok@example.com")
    smtp.failure = smtplib.SMTPRecipientsRefused({"bad@example.com": (550, b"no")})
    _run(first)
    smtp.failure = None
    _run(second)
    _run(first, attempts=2)
    assert sorted(m["To"] for m in smtp.sent) == ["bad@example.com", "ok@example.com"]


def test_new_user_pending_skips_a_user_approved_meanwhile(smtp: FakeSmtp) -> None:
    (email_id,) = _admin_notices("admin@example.com")
    with new_session() as db:
        row = db.get_one(Email, email_id)
        db.get_one(User, row.ref_id).status = UserStatus.ACTIVE
        db.commit()
    _run(email_id)
    row, job = _state(email_id)
    assert smtp.sent == []
    assert row.last_error == "user no longer pending"
    assert job is None


def test_new_user_pending_skips_a_demoted_admin(smtp: FakeSmtp) -> None:
    (email_id,) = _admin_notices("old@example.com")
    with new_session() as db:
        db.scalars(
            select(User).where(User.email == "old@example.com")
        ).one().role = UserRole.MEMBER
        db.commit()
    _run(email_id)
    row, job = _state(email_id)
    assert smtp.sent == []
    assert row.last_error == "recipient no longer an admin"
    assert job is None


def test_the_final_attempt_fails_the_row_and_warns(
    smtp: FakeSmtp,
    caplog: pytest.LogCaptureFixture,
) -> None:
    email_id = _queued(EmailTemplate.SIGNUP_ATTEMPT, recipient="a@example.com")
    smtp.failure = OSError("down")
    with caplog.at_level(logging.WARNING):
        _run(email_id, attempts=EMAIL_ATTEMPTS_CAP)
    row, job = _state(email_id)
    assert row.failed_at is not None
    assert row.last_error
    assert job is None
    assert "a@example.com" not in caplog.text
    assert any(r.levelno == logging.WARNING for r in caplog.records)


def test_past_the_cap_gives_up_without_sending(smtp: FakeSmtp) -> None:
    email_id = _queued(EmailTemplate.SIGNUP_ATTEMPT, recipient="a@example.com")
    _run(email_id, attempts=EMAIL_ATTEMPTS_CAP + 1)
    row, job = _state(email_id)
    assert row.last_error == f"gave up after {EMAIL_ATTEMPTS_CAP + 1} attempts"
    assert row.failed_at is not None
    assert job is None
    assert smtp.sent == []


def test_smtp_turned_off_since_the_write_fails_the_row(
    smtp: FakeSmtp,
) -> None:
    email_id = _queued(EmailTemplate.SIGNUP_ATTEMPT, recipient="a@example.com")
    settings_override(mode="server", auth={"smtp_host": None})
    _run(email_id)
    row, job = _state(email_id)
    assert row.last_error == "SMTP not configured"
    assert row.failed_at is not None
    assert job is None
