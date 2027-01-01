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
    PasswordResetLink,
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


def _pending(db: Session, username: str = "newbie") -> PendingSignup:
    pending = PendingSignup(
        username=username,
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
    with new_session() as db:
        sibling = _pending(db, "sibling")
        sibling.token_hash = digest("the-siblings-link")
        db.commit()
        sibling_id = sibling.id
    smtp.failure = OSError("down")
    _run(email_id)
    smtp.failure = None
    _run(email_id, attempts=2)
    assert len(smtp.sent) == 1
    with new_session() as db:
        pending = db.get_one(PendingSignup, pending_id)
        assert pending.token_hash == digest(smtp.token())
        sibling = db.get_one(PendingSignup, sibling_id)
        assert sibling.token_hash == digest("the-siblings-link")
    assert pending.expires_at > utcnow() + timedelta(hours=23)


def test_a_failed_send_waits_out_a_backoff_and_stores_no_password(
    smtp: FakeSmtp,
) -> None:
    email_id = _queued(EmailTemplate.SIGNUP_ATTEMPT, recipient="a@example.com")
    smtp.failure = smtplib.SMTPAuthenticationError(535, f"no {PASSWORD}".encode())

    _run(email_id)

    row, job = _state(email_id)
    assert (row.sent_at, row.failed_at, row.attempts) == (None, None, 1)
    assert row.last_error
    assert PASSWORD not in row.last_error
    assert job is not None
    assert job.claimed_by is None
    assert job.run_after > utcnow()


def test_a_mail_with_nobody_left_to_send_it_to_fails_its_row(smtp: FakeSmtp) -> None:
    """Each reason leaves the job closed and nothing sent."""
    missing = uuid.uuid4()
    expired, pending_id = _verification()
    approved, demoted, disabled = _admin_notices(
        "stays@example.com", "goes@example.com", "off@example.com"
    )
    with new_session() as db:
        db.get_one(PendingSignup, pending_id).expires_at = utcnow() - timedelta(
            minutes=1
        )
        goes = db.scalars(select(User).where(User.email == "goes@example.com")).one()
        goes.role = UserRole.MEMBER
        off = db.scalars(select(User).where(User.email == "off@example.com")).one()
        off.status = UserStatus.DISABLED
        mute = add_user(db).id
        db.commit()
    reasons = {
        _queued(EmailTemplate.VERIFICATION, ref_id=missing): "signup no longer pending",
        expired: "signup no longer pending",
        _queued(EmailTemplate.ACCOUNT_APPROVED, ref_id=missing): "user deleted",
        _queued(EmailTemplate.ACCOUNT_APPROVED, ref_id=mute): "user has no email",
        demoted: "recipient no longer an active admin",
        disabled: "recipient no longer an active admin",
    }

    for email_id in reasons:
        _run(email_id)
    with new_session() as db:
        user_id = db.get_one(Email, approved).ref_id
        db.get_one(User, user_id).status = UserStatus.ACTIVE
        db.commit()
    _run(approved)
    reasons[approved] = "user no longer pending"

    for email_id, reason in reasons.items():
        row, job = _state(email_id)
        assert row.last_error == reason
        assert row.failed_at is not None
        assert job is None
    assert smtp.sent == []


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


def test_only_the_admin_notice_holds_the_chosen_name(smtp: FakeSmtp) -> None:
    """A stranger types the name, and the other mails go to unproven addresses."""
    name = "evil.example.com"
    with new_session() as db:
        pending_id = _pending(db, name).id
        add_user(db, role=UserRole.ADMIN, email="admin@example.com")
        user_id = add_user(
            db, username=name, status=UserStatus.PENDING, email="u@example.com"
        ).id
        add_user(
            db, username=f"{name}.org", email="r@example.com", email_confirmed=True
        )
        (notice,) = [row.id for row in queue_admin_notice(db, user_id)]
        db.commit()
    unproven = [
        _queued(EmailTemplate.VERIFICATION, ref_id=pending_id),
        _queued(EmailTemplate.SIGNUP_ATTEMPT, recipient="u@example.com"),
        _queued(EmailTemplate.ACCOUNT_APPROVED, ref_id=user_id),
        _reset_mail("r@example.com"),
    ]

    for email_id in [notice, *unproven]:
        _run(email_id)

    admin_mail, *others = [
        [
            m["Subject"],
            *(
                m.get_body(preferencelist=(kind,)).get_content()
                for kind in ("html", "plain")
            ),
        ]
        for m in smtp.sent
    ]
    assert all(name in body for body in admin_mail[1:])
    assert len(others) == len(unproven)
    assert not [part for mail in others for part in mail if name in part]


def test_a_refused_admin_retries_alone(smtp: FakeSmtp) -> None:
    first, second = _admin_notices("bad@example.com", "ok@example.com")
    smtp.failure = smtplib.SMTPRecipientsRefused({"bad@example.com": (550, b"no")})
    _run(first)
    smtp.failure = None
    _run(second)
    _run(first, attempts=2)
    assert sorted(m["To"] for m in smtp.sent) == ["bad@example.com", "ok@example.com"]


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


def _reset_mail(address: str = "u@example.com") -> uuid.UUID:
    return _queued(EmailTemplate.PASSWORD_RESET, recipient=address)


def _link_hashes() -> set[str]:
    with new_session() as db:
        return set(db.scalars(select(PasswordResetLink.token_hash)))


@pytest.mark.parametrize("stored", ["u@example.com", "U@Example.com"])
def test_a_reset_mail_goes_to_the_stored_address_with_a_link_for_an_hour(
    smtp: FakeSmtp, stored: str
) -> None:
    with new_session() as db:
        user_id = add_user(db, email=stored, email_confirmed=True).id

    _run(_reset_mail())

    assert [m["To"] for m in smtp.sent] == [stored]
    with new_session() as db:
        link = db.scalars(select(PasswordResetLink)).one()
    assert link.token_hash == digest(smtp.token())
    assert (link.user_id, link.email) == (user_id, stored)
    left = link.expires_at - utcnow()
    assert timedelta(minutes=59) < left <= timedelta(hours=1)


@pytest.mark.parametrize(
    "account",
    [
        None,
        {"status": UserStatus.PENDING, "email_confirmed": True},
        {"status": UserStatus.DISABLED, "email_confirmed": True},
        {"email_confirmed": False},
    ],
    ids=["unknown", "waiting", "disabled", "unconfirmed"],
)
def test_an_address_that_may_not_reset_gets_no_mail_and_no_link(
    smtp: FakeSmtp, account: dict[str, object] | None
) -> None:
    if account is not None:
        with new_session() as db:
            add_user(db, email="u@example.com", **account)
    email_id = _reset_mail()

    _run(email_id)

    row, job = _state(email_id)
    assert row.last_error == "no account to reset"
    assert row.failed_at is not None
    assert job is None
    assert smtp.sent == []
    assert _link_hashes() == set()


def test_a_retried_reset_mail_keeps_the_link_of_the_failed_attempt(
    smtp: FakeSmtp,
) -> None:
    """The server may have accepted a mail whose send still raised."""
    with new_session() as db:
        add_user(db, email="u@example.com", email_confirmed=True)
    email_id = _reset_mail()
    smtp.failure = OSError("down")
    _run(email_id)
    (first,) = _link_hashes()
    smtp.failure = None

    _run(email_id, attempts=2)

    assert _link_hashes() == {first, digest(smtp.token())}
    assert first != digest(smtp.token())
