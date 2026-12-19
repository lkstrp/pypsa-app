"""The archive state machine: drain a settled run's console and store it as one blob."""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import TYPE_CHECKING

from sqlalchemy import select, update

from pypsa_app.backend.bucket import bucket
from pypsa_app.backend.database import begin_write, new_session
from pypsa_app.backend.errors import NotFoundError, UnavailableError
from pypsa_app.backend.models import Run, RunLogState
from pypsa_app.backend.models.base import utcnow
from pypsa_app.backend.models.runs import FINAL_LOG_STATES
from pypsa_app.backend.services.projects.publish import HubStore
from pypsa_app.backend.services.runs.console import _files
from pypsa_app.backend.services.runs.console._drain import ConsoleTail, chunks
from pypsa_app.backend.services.store.pending import claim_digests
from runner import checkpoint
from runner.plugin.pypsa_app_snapshot import hash_file, upload_blob

if TYPE_CHECKING:
    from datetime import datetime, timedelta

logger = logging.getLogger(__name__)

_CLAIM_TRIES = 3  # uploads of the run log before giving up on the collector
# Chunks one attempt reads from a job still running, 1 MiB; the next retry goes on.
_LIVE_CHUNKS = 16
_STORED = frozenset({RunLogState.ARCHIVED, RunLogState.PARTIAL})


async def archive(
    run_id: uuid.UUID, tail: ConsoleTail | None, *, window: timedelta
) -> bool:
    """Archive the run's console log and record the outcome in `Run.log_state`.

    True when done: a final state is committed or nothing was left to do. False
    when the backend is unavailable or its job still running inside `window` of the
    settle and the caller should retry later. An upload failure propagates.
    """
    started = await asyncio.to_thread(_begin, run_id)
    if started is None:
        return True
    started_at, completed_at = started

    drained = await _drain(
        run_id, tail, in_window=completed_at is None or utcnow() - completed_at < window
    )
    if drained is None:
        return False
    degraded, missing = drained
    # Kept across an upload failure, so the retry still knows the log is partial.
    _files.mark_incomplete(run_id, incomplete=degraded)

    size = _files.size(run_id)
    if size == 0:
        # A started run with nothing kept lost its output, an unstarted one had none.
        final = (
            RunLogState.LOST
            if (degraded or missing) and started_at is not None
            else RunLogState.NONE
        )
        await asyncio.to_thread(_finish, run_id, final, None)
        _files.delete(run_id)
        return True
    shared = bucket()
    if shared is None:
        _files.mark_incomplete(run_id, incomplete=False)
        await asyncio.to_thread(_finish, run_id, RunLogState.LOCAL, None)
        return True
    final = RunLogState.PARTIAL if degraded else RunLogState.ARCHIVED
    digest = await asyncio.to_thread(_upload_and_claim, run_id, final)
    logger.info("Run %s: console log archived as %s (%s)", run_id, digest, final)
    _files.delete(run_id)
    return True


async def _drain(
    run_id: uuid.UUID, tail: ConsoleTail | None, *, in_window: bool
) -> tuple[bool, bool] | None:
    """Append the backend's remaining output to the local log.

    Return (degraded, missing): whether the log stops short of the output and
    whether the backend job is gone. None to retry later, with the local log
    marked incomplete when this attempt stopped mid-drain.
    """
    # An earlier attempt that stopped mid-drain left the local log a prefix.
    earlier = _files.is_incomplete(run_id)
    if tail is None:
        return earlier, True
    read_any, stopped = False, False
    try:
        # Append chunk by chunk: memory stays flat and a later failure keeps them.
        async for chunk in chunks(
            tail, _files.cursor(run_id), live_chunks=_LIVE_CHUNKS
        ):
            # A job still running (a stop job retrying) may write more.
            read_any, stopped = True, not chunk.exited
            _files.append(run_id, chunk.data, cursor=chunk.next_offset)
    except UnavailableError:
        stopped = True
    except NotFoundError:
        # A chunk before it came back full, so more output was pending.
        return earlier or read_any, True
    if not stopped:
        return False, False
    if not in_window:
        return True, False
    if read_any:
        _files.mark_incomplete(run_id, incomplete=True)
    return None


def _begin(run_id: uuid.UUID) -> tuple[datetime | None, datetime | None] | None:
    """Mark the run `archiving`, None when it is gone or already final.

    A log already in the bucket drops the local copy an attempt that died between
    its claim and its delete left behind.
    """
    with new_session() as db:
        begin_write(db)
        run = db.scalar(select(Run).where(Run.id == run_id).with_for_update())
        if run is None or run.log_state in FINAL_LOG_STATES:
            stored = run is not None and run.log_state in _STORED
            db.rollback()
            if stored:
                _files.delete(run_id)
            return None
        run.log_state = RunLogState.ARCHIVING
        out = (run.started_at, run.completed_at)
        db.commit()
        return out


def _finish(run_id: uuid.UUID, state: RunLogState, digest: str | None) -> None:
    with new_session() as db:
        values: dict[str, object] = {"log_state": state}
        if digest is not None:
            values["log_hash"] = digest
        db.execute(
            update(Run)
            .where(Run.id == run_id, Run.log_state == RunLogState.ARCHIVING)
            .values(**values)
        )
        db.commit()


def _upload_and_claim(run_id: uuid.UUID, state: RunLogState) -> str:
    """Upload the local log and set `log_hash` and `state` with the digest's claim."""
    shared = bucket()
    assert shared is not None  # noqa: S101
    path = _files.log_path(run_id)
    digest, size = hash_file(path), path.stat().st_size
    store = HubStore(new_session, shared, uuid.UUID(int=0))
    for _ in range(_CLAIM_TRIES):
        upload_blob(store, digest, size, path)
        checkpoint("runs.console.archive.log_uploaded")
        with new_session() as db:
            # One transaction, so the collector cannot delete the claimed blob first.
            if claim_digests(db, shared, [digest])[digest] == size:
                db.execute(
                    update(Run)
                    .where(Run.id == run_id, Run.log_state == RunLogState.ARCHIVING)
                    .values(log_hash=digest, log_state=state)
                )
                db.commit()
                return digest
            db.rollback()
    msg = f"the collector keeps deleting the log blob {digest}"
    raise UnavailableError(msg)
