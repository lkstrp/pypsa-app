"""A fake SMTP: captures what ``_smtp_send`` gets, and drains the ``email`` jobs."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from pypsa_app.backend.models import Email, Job
from pypsa_app.backend.services.accounts import email as email_service
from tests.support.jobs import drain_jobs

if TYPE_CHECKING:
    from email.message import EmailMessage

    from sqlalchemy.orm import Session

_TOKEN = re.compile(r"token=([\w-]+)")


class FakeSmtp:
    """The messages the service handed to ``_smtp_send``, oldest first."""

    def __init__(self) -> None:
        self.sent: list[EmailMessage] = []
        self.failure: Exception | None = None

    def send(self, message: EmailMessage) -> None:
        """Stand in for ``_smtp_send``: raise ``failure`` if set, else capture."""
        if self.failure is not None:
            raise self.failure
        self.sent.append(message)

    def drain(self) -> int:
        """Run every due ``email`` job, returning how many ran."""
        return drain_jobs(kinds=("email",))

    def deliver_token(self) -> str:
        """Deliver the queued mails and return the token of the latest one."""
        self.drain()
        return self.token()

    def to(self, address: str) -> list[EmailMessage]:
        """The captured messages addressed to ``address``."""
        return [m for m in self.sent if address in (m["To"] or "")]

    def subjects(self) -> list[str]:
        """The subject of every captured message."""
        return [m["Subject"] for m in self.sent]

    def token(self) -> str:
        """The verification token in the latest captured message."""
        body = self.sent[-1].get_body(preferencelist=("plain",))
        assert body is not None
        found = _TOKEN.search(body.get_content())
        assert found is not None, "the latest mail has no verification link"
        return found.group(1)


def outbox(db: Session) -> tuple[list[Email], list[Job]]:
    """Every ``emails`` row and every ``email`` job, as the database holds them."""
    db.expire_all()
    return (
        list(db.scalars(select(Email))),
        list(db.scalars(select(Job).where(Job.kind == "email"))),
    )


@pytest.fixture
def smtp(monkeypatch: pytest.MonkeyPatch) -> FakeSmtp:
    """Capture every message ``_smtp_send`` gets, with no connection made."""
    fake = FakeSmtp()
    monkeypatch.setattr(email_service, "_smtp_send", fake.send)
    return fake
