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

from pypsa_app.backend.models import Run, RunStatus, StorePendingUpload
from pypsa_app.backend.settings import settings

# Mirrors services.runs.status.TERMINAL_STATUSES, which the store layer sits
# below and cannot import.
_TERMINAL = frozenset(
    {RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CANCELLED, RunStatus.CRASHED}
)


def record_pending(db: Session, digests: Iterable[str], run_id: uuid.UUID) -> None:
    """Record one (digest, run) row per digest, keeping an existing one."""
    wanted = set(digests)
    if not wanted:
        return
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
    db.commit()


def clear_pending(db: Session, digests: Iterable[str | None]) -> None:
    """Delete the rows naming these digests, in the caller's transaction."""
    named = {d for d in digests if d is not None}
    if named:
        db.execute(
            delete(StorePendingUpload).where(StorePendingUpload.digest.in_(named))
        )


def may_commit(
    status: RunStatus,
    completed_at: datetime | None,
    now: datetime,
    *,
    published: bool | None,
) -> bool:
    """Whether a run can still commit: unpublished, live, or in the token grace."""
    grace = timedelta(seconds=settings.run_token_grace)
    return (
        published is False
        or status not in _TERMINAL
        or (completed_at is not None and completed_at + grace >= now)
    )


def digest_pending_live(db: Session, digest: str, now: datetime) -> bool:
    """Whether a live pending row names ``digest``, deleting nothing."""
    rows = db.execute(
        select(Run.status, Run.published, Run.completed_at)
        .join(StorePendingUpload, Run.id == StorePendingUpload.run_id)
        .where(StorePendingUpload.digest == digest)
    ).all()
    return any(
        may_commit(status, done, now, published=pub) for status, pub, done in rows
    )


def pending_upload_live(db: Session, now: datetime) -> set[str]:
    """The digests the collector must keep, deleting the expired rows.

    A row is live while its run has an unpublished snapshot, is not terminal, or
    completed within ``run_token_grace`` seconds (the token rule).
    """
    rows = db.execute(
        select(
            StorePendingUpload.id,
            StorePendingUpload.digest,
            Run.status,
            Run.published,
            Run.completed_at,
        ).join(Run, Run.id == StorePendingUpload.run_id)
    ).all()
    live: set[str] = set()
    expired: list[uuid.UUID] = []
    for row_id, digest, status, published, completed_at in rows:
        if may_commit(status, completed_at, now, published=published):
            live.add(digest)
        else:
            expired.append(row_id)
    if expired:
        db.execute(delete(StorePendingUpload).where(StorePendingUpload.id.in_(expired)))
        db.commit()
    return live
