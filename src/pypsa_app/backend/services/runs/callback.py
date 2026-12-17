"""Notifying an external system that a run settled.

``record_callback`` writes a ``callbacks`` outbox row and queues its ``callback`` job
in the caller's transaction, so the callback commits with the status. It also holds
the callback URL checks.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import CallbackOutbox, RunStatus
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session


def is_allowed_callback_host(host: str, allowed: list[str]) -> bool:
    """Whether ``host`` is one of ``allowed`` or a subdomain of one."""
    return any(host == d or host.endswith(f".{d}") for d in allowed)


def check_callback_domain(url: str | None) -> None:
    """Raise ``UnprocessableError`` unless ``url`` is absent or on an allowed host."""
    if url is None:
        return
    allowed = settings.resolved_callback_domains
    if not allowed:
        msg = "Callbacks are not enabled on this server"
        raise UnprocessableError(msg)
    host = urlparse(url).hostname or ""
    if not is_allowed_callback_host(host, allowed):
        msg = f"callback_url host '{host}' is not in the allowed domains"
        raise UnprocessableError(msg)


def redacted_callback_url(url: str | None) -> str | None:
    """``url`` with its path, query and credentials replaced by ``***``."""
    if not url:
        return None
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.hostname}/***"


def record_callback(
    db: Session,
    run_id: uuid.UUID,
    status: RunStatus,
    url: str,
    settled_at: datetime,
) -> uuid.UUID:
    """Write the outbox row for a settle and queue its ``callback`` job, uncommitted."""
    if settled_at.tzinfo is None:
        settled_at = settled_at.replace(tzinfo=UTC)
    row = CallbackOutbox(
        run_id=run_id,
        url=str(url),
        payload={
            "type": "run.settled",
            "timestamp": settled_at.isoformat(),
            "data": {"run_id": str(run_id), "status": status.value},
        },
    )
    db.add(row)
    db.flush()
    queue.enqueue(db, "callback", row.id, group_key=None)
    return row.id
