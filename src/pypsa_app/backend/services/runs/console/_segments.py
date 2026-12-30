"""Live console log slices stored in the bucket as `RunLogSegment` rows.

Rows exist only while the log is live, `archive` folds them into the archive blob.
"""

from __future__ import annotations

import logging
import uuid
from typing import TYPE_CHECKING

from sqlalchemy import delete as sql_delete
from sqlalchemy import select

from pypsa_app.backend.bucket import bucket
from pypsa_app.backend.database import begin_write, new_session
from pypsa_app.backend.models import Run, RunLogSegment, RunLogState
from pypsa_app.backend.services.projects.publish import HubStore
from pypsa_app.backend.services.runs.console import _files
from pypsa_app.backend.services.store.pending import claim_digests
from pypsa_app.backend.workdir.paths import content_store
from runner import checkpoint
from runner.plugin.pypsa_app_snapshot import hash_file, upload_blob

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

_CLAIM_TRIES = 3  # uploads of a segment before giving up on the collector
_COPY_BLOCK = 1 << 20


def load(run_id: uuid.UUID) -> list[RunLogSegment]:
    """Return the run's segment rows in `seq` order, detached from any session."""
    with new_session() as db:
        rows = list(
            db.scalars(
                select(RunLogSegment)
                .where(RunLogSegment.run_id == run_id)
                .order_by(RunLogSegment.seq)
            )
        )
        db.expunge_all()
    return rows


def fetch(
    run_id: uuid.UUID, rows: list[RunLogSegment]
) -> list[tuple[RunLogSegment, Path]]:
    """Return the rows with their blobs, in order.

    A blob missing from the store ends the list and logs a warning, other fetch
    errors raise.
    """
    out: list[tuple[RunLogSegment, Path]] = []
    for row in rows:
        path = _fetch(run_id, row, strict=True)
        if path is None:
            break
        out.append((row, path))
    return out


def gapless(run_id: uuid.UUID, rows: list[RunLogSegment]) -> list[RunLogSegment]:
    """Return the leading rows that start at offset 0 without gaps, by offsets alone."""
    out: list[RunLogSegment] = []
    for row in rows:
        if row.offset != end_of(out):
            logger.warning(
                "Run %s: console segment %s starts at %s, expected %s",
                run_id,
                row.seq,
                row.offset,
                end_of(out),
            )
            break
        out.append(row)
    return out


def _fetch(run_id: uuid.UUID, row: RunLogSegment, *, strict: bool) -> Path | None:
    """Return the local path of the row's blob, None when the fetch fails.

    With ``strict`` only a blob missing from the store returns None, others raise.
    """
    try:
        path = content_store().local_path(row.digest)
        if not path.is_file():
            msg = f"console segment blob {row.digest} is missing"
            raise FileNotFoundError(msg)  # noqa: TRY301 handled just below
    except Exception as e:
        if strict and not isinstance(e, FileNotFoundError):
            raise
        logger.warning(
            "Run %s: fetching console segment %s failed",
            run_id,
            row.seq,
            exc_info=True,
        )
        return None
    return path


def read(run_id: uuid.UUID, offset: int, limit: int) -> bytes | None:
    """Up to ``limit`` bytes from ``offset`` of the stitched segments.

    None when the run has no usable segment. A blob missing from the store ends the
    bytes there, any other fetch error raises.
    """
    rows = gapless(run_id, load(run_id))
    if not rows:
        return None
    return _stitch(run_id, rows, offset, limit, strict=True)


def tail(run_id: uuid.UUID, max_bytes: int) -> str | None:
    """Return the last ``max_bytes`` of the stitched segments, None without one."""
    rows = gapless(run_id, load(run_id))
    if not rows:
        return None
    end = end_of(rows)
    start = max(0, end - max_bytes)
    return _files.tail_text(
        _stitch(run_id, rows, start, end - start, strict=False), start
    )


def _stitch(
    run_id: uuid.UUID,
    rows: list[RunLogSegment],
    offset: int,
    limit: int,
    *,
    strict: bool,
) -> bytes:
    """Read ``[offset, offset + limit)``, fetching only the blobs of rows it overlaps.

    A blob that fails to fetch or read ends the bytes there, with ``strict`` only a
    missing one does and other fetch errors raise.
    """
    parts: list[bytes] = []
    stop = offset + limit
    for row in rows:
        seg_end = row.offset + row.length
        if seg_end <= offset:
            continue
        if row.offset >= stop:
            break
        path = _fetch(run_id, row, strict=strict)
        if path is None:
            break
        lo = max(offset, row.offset)
        data = _files.read_at(path, lo - row.offset, min(stop, seg_end) - lo)
        if data is None:
            break
        parts.append(data)
    return b"".join(parts)


def end_of(rows: list[RunLogSegment]) -> int:
    """Return the end offset of the last row, 0 without rows."""
    return rows[-1].offset + rows[-1].length if rows else 0


def flush_segment(run_id: uuid.UUID) -> int:
    """Cut the local file's unsegmented tail into a segment, return the segment end.

    An upload error propagates. A segment that arrives after the log left `live`,
    or behind another cut, is dropped and its blob is left to the GC. A regrown
    local log is never cut, its offsets do not match the segments'.
    """
    shared = bucket()
    with new_session() as db:
        last = _last_row(db, run_id)
        end = 0 if last is None else last.offset + last.length
        project_id = db.scalar(select(Run.project_id).where(Run.id == run_id))
    if shared is None or project_id is None or _files.was_regrown(run_id):
        return end
    # Cut to the drain marker, so the row records the backend offset its end maps
    # to. Bytes past the marker are an append in flight or a crash's leftover. The
    # marker is read first: an append writes it after its bytes, so the size read
    # next covers it.
    marker = _files.cursor(run_id)
    local = _files.size(run_id)
    cursor, stop = (
        marker if marker is not None and marker[1] <= local else (None, local)
    )
    if stop <= end:
        return end
    path = _files.run_dir(run_id) / f"segment-{uuid.uuid4().hex}.tmp"
    try:
        if not _copy(_files.log_path(run_id), path, end, stop):
            return end
        checkpoint("runs.console.segment.copied")
        length = path.stat().st_size
        digest = hash_file(path)
        store = HubStore(new_session, shared, project_id)
        for _ in range(_CLAIM_TRIES):
            upload_blob(store, digest, length, path)
            claimed = _insert(run_id, end, length, digest, cursor)
            if claimed is not None:
                return end + length if claimed else end
    finally:
        path.unlink(missing_ok=True)
    msg = f"the collector keeps deleting the segment blob {digest}"
    raise RuntimeError(msg)


def _copy(src: Path, dst: Path, start: int, stop: int) -> bool:
    """Copy bytes ``[start, stop)`` of ``src`` to ``dst``, False when src is gone."""
    try:
        with src.open("rb") as r, dst.open("wb") as w:
            r.seek(start)
            left = stop - start
            while left > 0 and (block := r.read(min(_COPY_BLOCK, left))):
                w.write(block)
                left -= len(block)
    except FileNotFoundError:
        return False
    return True


def _last_row(db: Session, run_id: uuid.UUID) -> RunLogSegment | None:
    """Return the run's highest-`seq` segment row, None without one."""
    return db.scalar(
        select(RunLogSegment)
        .where(RunLogSegment.run_id == run_id)
        .order_by(RunLogSegment.seq.desc())
        .limit(1)
    )


def _insert(
    run_id: uuid.UUID, end: int, length: int, digest: str, cursor: int | None
) -> bool | None:
    """Insert the segment row under the run lock.

    The regrown marker is checked again here: the monitor sets it under the same
    lock, so a log recreated during the copy drops the cut. True when inserted,
    False when dropped, None when the digest's claim failed and the blob must be
    uploaded again.
    """
    with new_session() as db:
        begin_write(db)
        run = db.scalar(select(Run).where(Run.id == run_id).with_for_update())
        last = _last_row(db, run_id)
        current = 0 if last is None else last.offset + last.length
        if run is None or run.log_state != RunLogState.LIVE or current != end:
            db.rollback()
            logger.debug("Run %s: dropped a late console segment", run_id)
            return False
        if _files.was_regrown(run_id):
            db.rollback()
            logger.debug("Run %s: dropped a segment cut from a regrown log", run_id)
            return False
        shared = bucket()
        assert shared is not None  # noqa: S101
        if claim_digests(db, shared, [digest])[digest] != length:
            db.rollback()
            return None
        db.add(
            RunLogSegment(
                run_id=run_id,
                seq=1 if last is None else last.seq + 1,
                offset=end,
                length=length,
                digest=digest,
                cursor=cursor,
            )
        )
        db.commit()
        return True


def reset(run_id: uuid.UUID) -> None:
    """Drop the run's segment rows and unlink its local log.

    A resumed attempt re-tails from 0, so the old offsets would be wrong.
    """
    with new_session() as db:
        db.execute(sql_delete(RunLogSegment).where(RunLogSegment.run_id == run_id))
        db.commit()
    _files.reset(run_id)
