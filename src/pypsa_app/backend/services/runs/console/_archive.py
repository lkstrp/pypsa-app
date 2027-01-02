"""The archive state machine: drain a settled run's console and store it as one blob."""

from __future__ import annotations

import asyncio
import logging
import shutil
import uuid
from contextlib import aclosing
from typing import TYPE_CHECKING

from sqlalchemy import delete, select, update

from pypsa_app.backend.bucket import bucket
from pypsa_app.backend.database import begin_write, new_session
from pypsa_app.backend.errors import NotFoundError, UnavailableError
from pypsa_app.backend.models import Run, RunLogSegment, RunLogState
from pypsa_app.backend.models.base import utcnow
from pypsa_app.backend.models.runs import FINAL_LOG_STATES
from pypsa_app.backend.services.projects.publish import HubStore
from pypsa_app.backend.services.runs.console import _files, _segments
from pypsa_app.backend.services.runs.console._drain import (
    ConsoleTail,
    chunks,
    reached_end,
)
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
    settle and the caller should retry later. An upload or segment fetch failure
    propagates.
    """
    started = await asyncio.to_thread(_begin, run_id)
    if started is None:
        return True
    started_at, completed_at, project_id = started

    await asyncio.to_thread(_restore_segments, run_id, replayable=tail is not None)
    settled = await _drain(
        run_id, tail, in_window=completed_at is None or utcnow() - completed_at < window
    )
    if not settled:
        return False
    # Only a drain that read the exited job's last chunk proves the log whole.
    complete = _files.is_complete(run_id)

    size = _files.size(run_id)
    if size == 0:
        # A started run with nothing kept lost its output, an unstarted one had none.
        final = (
            RunLogState.LOST
            if not complete and started_at is not None
            else RunLogState.NONE
        )
        await asyncio.to_thread(_finish, run_id, final, None)
        _files.delete(run_id)
        return True
    shared = bucket()
    if shared is None:
        await asyncio.to_thread(_finish, run_id, RunLogState.LOCAL, None)
        return True
    final = RunLogState.ARCHIVED if complete else RunLogState.PARTIAL
    digest = await asyncio.to_thread(_upload_and_claim, run_id, project_id, final)
    logger.info("Run %s: console log archived as %s (%s)", run_id, digest, final)
    _files.delete(run_id)
    return True


def _restore_segments(run_id: uuid.UUID, *, replayable: bool) -> None:
    """Rebuild a local log shorter than the segments from their blobs.

    The rebuilt file's bytes stop at the last trusted segment and the backend drain
    fills in the rest from the backend offset that segment recorded. Local bytes
    outnumber backend ones once invalid UTF-8 was replaced, so the rebuilt size is
    only the fallback for a segment cut without a drain marker. A rebuilt log ending
    in the limit notice is capped again. A fetch error other
    than a missing blob propagates, so the job retries. A regrown local log holds
    shifted bytes, so it is dropped first when segments or a ``replayable`` backend
    can stand in for it. Otherwise it is the only copy and is kept, never complete.
    """
    rows = _segments.gapless(run_id, _segments.load(run_id))
    if _files.was_regrown(run_id):
        if not rows and not replayable:
            _files.adopt_regrown(run_id)
            return
        _files.reset(run_id)
    # A local log covering the segments needs none of their blobs.
    if _files.size(run_id) >= _segments.end_of(rows):
        return
    prefix = _segments.fetch(run_id, rows)
    if _files.size(run_id) >= _segments.end_of([row for row, _ in prefix]):
        return
    _files.run_dir(run_id).mkdir(parents=True, exist_ok=True)
    tmp = _files.run_dir(run_id) / f"rebuild-{uuid.uuid4().hex}.tmp"
    try:
        with tmp.open("wb") as out:
            for _, path in prefix:
                with path.open("rb") as f:
                    shutil.copyfileobj(f, out, 1 << 20)
        # A stale cursor or complete mark would skip the bytes past the segments.
        _files.reset(run_id)
        # Before the file appears: a retry finding it would skip the rebuild and
        # trust its size.
        last = prefix[-1][0]
        if last.cursor is not None:
            _files.set_cursor(run_id, last.cursor, last.offset + last.length)
        _files.restore_cap(run_id, tmp)
        tmp.replace(_files.log_path(run_id))
    finally:
        tmp.unlink(missing_ok=True)


async def _drain(
    run_id: uuid.UUID, tail: ConsoleTail | None, *, in_window: bool
) -> bool:
    """Append the backend's remaining output to the local log.

    Marks the log complete on the exited job's last chunk. A capped log takes no
    more, so the tail is not read. False to retry later: the backend is unavailable
    or its job still running inside the window. Past the window, and with the
    backend gone, the log stays as far as it got.
    """
    if tail is None or _files.is_complete(run_id):
        return True
    offset = _files.resume(run_id)
    if _files.capped(run_id):
        return True
    try:
        # Append chunk by chunk: memory stays flat and a later failure keeps them.
        async with aclosing(chunks(tail, offset, live_chunks=_LIVE_CHUNKS)) as read:
            async for chunk in read:
                # A job still running (a stop job retrying) may write more, so only
                # an exited job's unfilled chunk ends the output.
                last = reached_end(chunk)
                offset = chunk.next_offset
                _files.append(run_id, chunk.data, cursor=offset, complete=last)
                if last or _files.capped(run_id):
                    return True
    except NotFoundError:
        return True
    except UnavailableError:
        pass
    return not in_window


def _begin(
    run_id: uuid.UUID,
) -> tuple[datetime | None, datetime | None, uuid.UUID] | None:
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
        out = (run.started_at, run.completed_at, run.project_id)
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
        db.execute(delete(RunLogSegment).where(RunLogSegment.run_id == run_id))
        db.commit()


def _upload_and_claim(
    run_id: uuid.UUID, project_id: uuid.UUID, state: RunLogState
) -> str:
    """Upload the local log and set `log_hash` and `state` with the digest's claim."""
    shared = bucket()
    assert shared is not None  # noqa: S101
    path = _files.log_path(run_id)
    digest, size = hash_file(path), path.stat().st_size
    store = HubStore(new_session, shared, project_id)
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
                db.execute(delete(RunLogSegment).where(RunLogSegment.run_id == run_id))
                db.commit()
                return digest
            db.rollback()
    msg = f"the collector keeps deleting the log blob {digest}"
    raise UnavailableError(msg)
