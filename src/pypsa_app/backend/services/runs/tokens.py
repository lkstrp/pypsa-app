"""Per-run bearer tokens for the store plugin, minted at submit."""

import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from pypsa_app.backend.models import Run
from pypsa_app.backend.services.runs.status import TERMINAL_STATUSES
from pypsa_app.backend.settings import settings


@dataclass(frozen=True)
class RunGrant:
    """What a valid run token authorises: writes on behalf of one run."""

    run_id: uuid.UUID
    project_id: uuid.UUID | None


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class RunSettledError(Exception):
    """The run is terminal, so it takes no new store token."""


def adopt_run_token_digest(db: Session, run_id: uuid.UUID, digest: str) -> bool:
    """Write ``digest`` as the run's token hash unless the run is terminal.

    One guarded UPDATE, so a cancel or delete committed in between always wins and
    no grant comes back on a settled run. False when the row is terminal or gone.
    """
    written = db.execute(
        update(Run)
        .where(Run.id == run_id, Run.status.not_in(TERMINAL_STATUSES))
        .values(store_token_hash=digest)
    )
    return bool(written.rowcount)


def mint_run_token(db: Session, run_id: uuid.UUID) -> str:
    """Create a token for a live run, write only its hash and return the plaintext.

    Raises:
        LookupError: The run does not exist.
        RunSettledError: The run is terminal.
    """
    token = secrets.token_urlsafe(32)
    if adopt_run_token_digest(db, run_id, _digest(token)):
        return token
    if db.get(Run, run_id) is None:
        msg = f"run {run_id} does not exist"
        raise LookupError(msg)
    msg = f"run {run_id} is settled"
    raise RunSettledError(msg)


def resolve_run_token(db: Session, token: str, *, now: datetime) -> RunGrant | None:
    """The grant for a token, or None when it is unknown or expired.

    A token lives while its run is not terminal and for ``run_token_grace``
    seconds after the run completes. A run whose snapshot is still unpublished
    keeps its token, so a late retry of the proposal still lands.
    """
    run = db.scalar(select(Run).where(Run.store_token_hash == _digest(token)))
    if run is None:
        return None
    if run.status in TERMINAL_STATUSES and run.published is not False:
        if run.completed_at is None:
            return None
        if run.completed_at + timedelta(seconds=settings.run_token_grace) < now:
            return None
    return RunGrant(run_id=run.id, project_id=run.project_id)
