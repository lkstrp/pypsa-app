"""One delivery attempt of a run-settle callback from the outbox, and its outcome."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING

import httpx

from pypsa_app.backend.database import db_now, new_session
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.jobs.liveness import current_instance_id
from pypsa_app.backend.models import CallbackOutbox
from pypsa_app.backend.process_state import Holder
from pypsa_app.backend.services.runs.callback import redacted_callback_url

if TYPE_CHECKING:
    import uuid

    from pypsa_app.backend.jobs.inloop import JobRef

logger = logging.getLogger(__name__)

_TIMEOUT = 5.0
_GONE = 410
_RETRY_AFTER_STATUSES = frozenset({429, 503})
_MIN_WAIT, _MAX_WAIT = queue.BACKOFF["callback"]

transport: Holder[httpx.AsyncBaseTransport | None] = Holder(lambda: None)
"""The HTTP transport, None for the real network. Tests install a mock."""
deadline: Holder[float] = Holder(lambda: 2 * _TIMEOUT)
"""Seconds for the whole POST: ``_TIMEOUT`` bounds each read, not a trickled body."""


def parse_retry_after(value: str | None) -> timedelta | None:
    """Parse a ``Retry-After`` value into a wait.

    The wait is clamped to the callback backoff's ``[base, cap]``; None when unparsable.
    """
    if not value:
        return None
    value = value.strip()
    try:
        seconds = float(value) if value.isdigit() else None
        if seconds is None:
            when = parsedate_to_datetime(value)
            if when.tzinfo is None:
                when = when.replace(tzinfo=UTC)
            seconds = (when - datetime.now(UTC)).total_seconds()
    except (TypeError, ValueError, OverflowError):
        return None
    seconds = max(seconds, _MIN_WAIT.total_seconds())
    return timedelta(seconds=min(seconds, _MAX_WAIT.total_seconds()))


def _scrub(exc: Exception, url: str) -> str:
    text = f"{type(exc).__name__}: {exc}".replace(url, redacted_callback_url(url) or "")
    return text.split("?")[0][:500]


def _load(ref_id: uuid.UUID) -> tuple[str, str, str] | None:
    """Load the url, body and webhook id of an open outbox row, None if none is left."""
    with new_session() as db:
        row = db.get(CallbackOutbox, ref_id)
        if row is None or row.sent_at or row.failed_at:
            queue.mark_done(db, "callback", ref_id)
            db.commit()
            return None
        return row.url, json.dumps(row.payload), str(row.id)


def _record(
    job: JobRef, status: int | None, error: str | None, retry_after: timedelta | None
) -> None:
    with new_session() as db:
        row = db.get(CallbackOutbox, job.ref_id)
        if row is None:
            queue.mark_done(db, "callback", job.ref_id)
            db.commit()
            return
        row.attempts += 1
        row.last_status = status
        row.last_error = error
        if error is None or status == _GONE:
            if error is None:
                row.sent_at = db_now()
            else:
                row.failed_at = db_now()
            queue.mark_done(db, "callback", job.ref_id)
            db.commit()
            return
        if row.attempts > queue.CALLBACK_RETRIES:
            row.failed_at = db_now()
            logger.warning(
                "Callback for run %s to %s failed for good",
                row.run_id,
                redacted_callback_url(row.url),
            )
            queue.mark_done(db, "callback", job.ref_id)
            db.commit()
            return
        db.commit()
        queue.fail(db, job.id, current_instance_id(), wait=retry_after)


async def deliver_callback(job: JobRef) -> None:
    """POST the outbox row of ``job`` once and settle the row and job by the outcome."""
    loaded = await asyncio.to_thread(_load, job.ref_id)
    if loaded is None:
        return
    url, body, webhook_id = loaded
    headers = {
        "content-type": "application/json",
        "webhook-id": webhook_id,
        "webhook-timestamp": str(int(time.time())),
    }
    status: int | None = None
    error: str | None = None
    retry_after: timedelta | None = None
    try:
        async with (
            asyncio.timeout(deadline.current()),
            httpx.AsyncClient(
                transport=transport.current(), timeout=_TIMEOUT, follow_redirects=False
            ) as client,
        ):
            response = await client.post(url, content=body, headers=headers)
        status = response.status_code
        if not response.is_success:
            error = f"HTTP {status}"
        if status in _RETRY_AFTER_STATUSES:
            retry_after = parse_retry_after(response.headers.get("retry-after"))
    except httpx.HTTPError as exc:
        error = _scrub(exc, url)
    except TimeoutError:
        error = "TimeoutError: no complete response within the deadline"
    await asyncio.to_thread(_record, job, status, error, retry_after)
