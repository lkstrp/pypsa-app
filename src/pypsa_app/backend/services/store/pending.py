"""Pending uploads: blobs a run was handed a presigned url for.

The collector protects these digests while the run's token is still good, so a
blob uploaded but not yet named by a commit is never swept.
"""

import uuid
from collections.abc import Iterable
from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.bucket.client import Bucket
from pypsa_app.backend.models import (
    Run,
    RunDelivery,
    RunStatus,
    StoreGcCandidate,
    StorePendingUpload,
)
from pypsa_app.backend.settings import settings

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

    Claims the digests from the collector in the same transaction and returns
    those of ``check`` whose blob is gone from the bucket. Only they are headed,
    by their single object alone with ``objects`` (upload parts), so a digest
    held only as a chunk list counts as gone.
    """
    wanted = set(digests)
    if not wanted:
        return set()
    have = set(
        db.scalars(
            select(StorePendingUpload.digest).where(
                StorePendingUpload.run_id == run_id,
                StorePendingUpload.digest.in_(wanted),
            )
        )
    )
    for digest in sorted(wanted - have):
        try:
            with db.begin_nested():
                db.add(StorePendingUpload(digest=digest, run_id=run_id))
        except IntegrityError:
            continue  # a concurrent presign recorded the same row
    sizes = claim_digests(db, bucket, wanted, check=check, objects=objects)
    db.commit()
    return {d for d, size in sizes.items() if size is None}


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
    blob the collector already deleted. With ``objects`` the size is the single
    object's, None for a blob held only as a chunk list.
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
    head = bucket.head if objects else bucket.head_blob
    return {d: head(d) for d in sorted(headed)}


def clear_pending(
    db: Session, digests: Iterable[str | None], run_id: uuid.UUID | None
) -> None:
    """Delete this run's rows naming these digests, in the caller's transaction.

    Another run's row for the same digest stays. Does nothing without a run.
    """
    named = {d for d in digests if d is not None}
    if named and run_id is not None:
        db.execute(
            delete(StorePendingUpload).where(
                StorePendingUpload.digest.in_(named),
                StorePendingUpload.run_id == run_id,
            )
        )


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


def digest_pending_live(db: Session, digest: str, now: datetime) -> bool:
    """Whether a live pending row names ``digest``, deleting nothing."""
    rows = db.execute(
        select(Run.status, Run.delivery, Run.completed_at)
        .join(StorePendingUpload, Run.id == StorePendingUpload.run_id)
        .where(StorePendingUpload.digest == digest)
    ).all()
    return any(
        may_commit(status, done, now, delivery=delivery)
        for status, delivery, done in rows
    )


def pending_upload_live(db: Session, now: datetime) -> set[str]:
    """Return the digests the collector must keep, deleting the expired rows.

    A row is live while its run has a pending delivery, is not terminal, or
    completed within ``runs.token_grace`` seconds (the token rule).
    """
    rows = db.execute(
        select(
            StorePendingUpload.id,
            StorePendingUpload.digest,
            Run.status,
            Run.delivery,
            Run.completed_at,
        ).join(Run, Run.id == StorePendingUpload.run_id)
    ).all()
    live: set[str] = set()
    expired: list[uuid.UUID] = []
    for row_id, digest, status, delivery, completed_at in rows:
        if may_commit(status, completed_at, now, delivery=delivery):
            live.add(digest)
        else:
            expired.append(row_id)
    if expired:
        db.execute(delete(StorePendingUpload).where(StorePendingUpload.id.in_(expired)))
        db.commit()
    return live
