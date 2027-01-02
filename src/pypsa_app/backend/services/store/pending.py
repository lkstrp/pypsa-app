"""Pending uploads: blobs a run was handed a presigned url for.

The collector protects these digests while the run's token is still good, so a
blob uploaded but not yet named by a commit is never swept.
"""

import logging
import uuid
from collections.abc import Iterable, Iterator, Mapping
from datetime import datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import ColumnElement, and_, delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.bucket.client import BUCKET_ERRORS, Bucket
from pypsa_app.backend.database import (
    STORE_PENDING_NAMESPACE,
    OwnerLock,
    advisory_xact_lock,
)
from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import (
    Run,
    RunDelivery,
    RunStatus,
    StoreGcCandidate,
    StorePendingUpload,
)
from pypsa_app.backend.services.store.tier import BlobTier
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from sqlalchemy.engine import CursorResult

logger = logging.getLogger(__name__)

# Rows one run may hold, so announcing digests cannot grow the table without end.
MAX_PENDING_UPLOADS = 200_000

# Mirrors services.runs.status.TERMINAL_STATUSES, which the store layer sits
# below and cannot import.
_TERMINAL = frozenset(
    {RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED, RunStatus.CRASHED}
)


def record_pending(
    db: Session,
    bucket: Bucket,
    digests: Iterable[str],
    run_id: uuid.UUID,
    *,
    check: Iterable[str] = (),
    objects: bool = False,
) -> set[str]:
    """Record one (digest, run) row per digest, keeping an existing one.

    Then claims the digests from the collector and returns those of ``check``
    whose blob is gone from the bucket. Only they are headed, by their single
    object alone with ``objects`` (upload parts), so a digest held only as a chunk
    list counts as gone. Refuses new digests that would take the run past
    ``MAX_PENDING_UPLOADS``.
    """
    wanted = set(digests)
    if not wanted:
        return set()
    # Two requests of one run must not both count the rows before either commits.
    advisory_xact_lock(db, OwnerLock(STORE_PENDING_NAMESPACE, run_id))
    have = set(
        db.scalars(
            select(StorePendingUpload.digest).where(
                StorePendingUpload.run_id == run_id,
                StorePendingUpload.digest.in_(wanted),
            )
        )
    )
    new = wanted - have
    if new:
        _check_room(db, run_id, len(new))
    for digest in sorted(new):
        try:
            with db.begin_nested():
                db.add(StorePendingUpload(digest=digest, run_id=run_id))
        except IntegrityError:
            continue  # a concurrent presign recorded the same row
    # The rows protect the blobs from here, so the lock is not held over the bucket.
    db.commit()
    sizes = claim_digests(db, bucket, wanted, check=check, objects=objects)
    db.commit()
    return {d for d, size in sizes.items() if size is None}


def _check_room(db: Session, run_id: uuid.UUID, new: int) -> None:
    held = db.execute(
        select(func.count())
        .select_from(StorePendingUpload)
        .where(StorePendingUpload.run_id == run_id)
    ).scalar_one()
    if held + new > MAX_PENDING_UPLOADS:
        msg = f"a run holds at most {MAX_PENDING_UPLOADS} pending uploads"
        raise UnprocessableError(msg)


def whole_blob_size(bucket: Bucket, digest: str) -> int | None:
    """Blob size, None when the blob or a part of a chunked one is gone.

    A chunk list outlives a lost part, and a reader then fails.
    """
    size = bucket.head(digest)
    if size is not None:
        return size
    chunks = bucket.chunk_list(digest)
    if chunks is None or any(bucket.head(p.hash) != p.size for p in set(chunks.parts)):
        return None
    return chunks.size


def claim_digests(
    db: Session,
    bucket: Bucket,
    digests: Iterable[str | None],
    *,
    check: Iterable[str] | None = None,
    objects: bool = False,
) -> dict[str, int | None]:
    """Take these blobs out of the collector's reach, in the caller's transaction.

    Deletes the candidate rows of the digests and of the parts of any chunked one,
    locking them in digest order. The collector locks a candidate row before
    deleting its blob, so on Postgres this waits for a delete in flight and, once
    the caller commits, the collector finds the row gone and skips. Returns the
    blob size of each digest in ``check`` (every digest by default), None for a
    blob the collector already deleted or a chunked one missing a part. With
    ``objects`` the size is the single object's, None for a blob held only as a
    chunk list.
    """
    wanted = {d for d in digests if d is not None}
    if not wanted:
        return {}
    candidates = set(
        db.scalars(
            select(StoreGcCandidate.digest).where(StoreGcCandidate.digest.in_(wanted))
        )
    )
    claimed = set(wanted)
    for digest in sorted(candidates):
        chunks = bucket.chunk_list(digest)
        if chunks is not None:
            claimed.update(part.hash for part in chunks.parts)
    # One ordered statement, the order the collector locks in too.
    locked = db.scalars(
        select(StoreGcCandidate.digest)
        .where(StoreGcCandidate.digest.in_(claimed))
        .order_by(StoreGcCandidate.digest)
        .with_for_update()
    ).all()
    if locked:
        db.execute(delete(StoreGcCandidate).where(StoreGcCandidate.digest.in_(locked)))
    headed = wanted if check is None else set(check)
    head = bucket.head if objects else partial(whole_blob_size, bucket)
    return {d: head(d) for d in sorted(headed)}


def clear_pending(
    db: Session,
    tier: BlobTier,
    sizes: Mapping[str, int | None],
    run_id: uuid.UUID | None,
) -> None:
    """Delete this run's rows of these blobs and of their parts, without committing.

    ``sizes`` maps each digest to its blob size, None when unknown. Another run's
    row for the same digest stays. Does nothing without a run.
    """
    if not sizes or run_id is None:
        return
    held = set(
        db.scalars(
            select(StorePendingUpload.digest).where(
                StorePendingUpload.run_id == run_id,
                StorePendingUpload.digest.in_(sizes),
            )
        )
    )
    if not held:
        return
    named = held | _parts_of(tier, {d: sizes[d] for d in held}, run_id)
    db.execute(
        delete(StorePendingUpload).where(
            StorePendingUpload.digest.in_(named),
            StorePendingUpload.run_id == run_id,
        )
    )


def _parts_of(
    tier: BlobTier, sizes: Mapping[str, int | None], run_id: uuid.UUID
) -> set[str]:
    """Part digests of the chunked blobs among these, none when the bucket fails."""
    parts: set[str] = set()
    if not isinstance(tier, Bucket):
        return parts
    try:
        for digest, size in sizes.items():
            # A blob of at most one part has no chunk list, so spare the bucket call.
            if size is not None and size <= settings.store.part_size:
                continue
            chunks = tier.chunk_list(digest)
            if chunks is not None:
                parts.update(part.hash for part in chunks.parts)
    except BUCKET_ERRORS:
        # The commit is sound without this, and the rows expire with the run.
        logger.warning(
            "Could not read the parts of an upload of run %s", run_id, exc_info=True
        )
    return parts


def may_commit(
    status: RunStatus,
    completed_at: datetime | None,
    now: datetime,
    *,
    delivery: RunDelivery,
) -> bool:
    """Whether a run can still commit: delivery pending, live, or in the token grace."""
    grace = timedelta(seconds=settings.runs.token_grace)
    return (
        delivery == RunDelivery.PENDING
        or status not in _TERMINAL
        or (completed_at is not None and completed_at + grace >= now)
    )


def _may_commit_sql(now: datetime) -> ColumnElement[bool]:
    """`may_commit` over ``Run`` rows, two-valued so that it can be negated."""
    cutoff = now - timedelta(seconds=settings.runs.token_grace)
    return or_(
        Run.delivery == RunDelivery.PENDING,
        Run.status.not_in(_TERMINAL),
        and_(Run.completed_at.is_not(None), Run.completed_at >= cutoff),
    )


def digest_pending_live(db: Session, digest: str, now: datetime) -> bool:
    """Whether a live pending row names ``digest``, deleting nothing."""
    row = db.scalar(
        select(StorePendingUpload.id)
        .join(Run, Run.id == StorePendingUpload.run_id)
        .where(StorePendingUpload.digest == digest, _may_commit_sql(now))
        .limit(1)
    )
    return row is not None


def expire_pending(db: Session, now: datetime) -> int:
    """Delete the rows of runs that can no longer commit, returning their number."""
    over = select(Run.id).where(~_may_commit_sql(now))
    result = db.execute(
        delete(StorePendingUpload)
        .where(StorePendingUpload.run_id.in_(over))
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return int(cast("CursorResult[Any]", result).rowcount)


def live_pending_digests(db: Session, now: datetime) -> Iterator[str]:
    """Stream the digests the collector must keep.

    Commit nothing while iterating: that would close the cursor.
    """
    yield from db.scalars(
        select(StorePendingUpload.digest)
        .join(Run, Run.id == StorePendingUpload.run_id)
        .where(_may_commit_sql(now))
        .distinct()
        .execution_options(yield_per=1000)
    )
