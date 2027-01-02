"""Job primitives: enqueue, lease renewal, reclaim, release, fail, snooze, done, cancel.

The primitives also cover pruning.

Lease, run_after, cancel flag, attempts and done_at are written only here, the
business row keeps the domain status.
"""

import math
import random
import uuid
from collections.abc import Collection, Sequence
from datetime import timedelta
from enum import IntEnum
from typing import TYPE_CHECKING, Any, NamedTuple, cast

from sqlalchemy import Select, and_, case, delete, exists, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased

from pypsa_app.backend.database import begin_write, db_now, for_update_skip_locked
from pypsa_app.backend.jobs.nudge import PENDING_KEY
from pypsa_app.backend.models import Job, NetworkSourceVerdict, VerdictKind
from pypsa_app.backend.settings import JobKind

if TYPE_CHECKING:
    from sqlalchemy.engine import CursorResult

LEASE: dict[JobKind, timedelta] = {
    "turn": timedelta(seconds=30),
    "run": timedelta(seconds=60),
    "settle": timedelta(seconds=60),
    "wake": timedelta(seconds=30),
    "reconcile": timedelta(seconds=60),
    "publish": timedelta(seconds=60),
    "delivery": timedelta(seconds=60),
    "stop": timedelta(seconds=60),
    "archive_log": timedelta(seconds=60),
    "meter": timedelta(seconds=60),
    "email": timedelta(seconds=60),
}
"""How long a claim or renewal holds a job; a lapsed lease is what marks it stale."""
BACKOFF_BASE = timedelta(seconds=30)
BACKOFF_CAP = timedelta(minutes=10)
BACKOFF: dict[JobKind, tuple[timedelta, timedelta]] = {
    **dict.fromkeys(LEASE, (BACKOFF_BASE, BACKOFF_CAP)),
    "email": (timedelta(seconds=30), timedelta(hours=5)),
}
"""Per kind, the wait after the first failed claim and its cap, doubling between."""
BACKOFF_JITTER = 0.1
JOB_RETENTION = timedelta(days=1)
RUN_ATTEMPTS_CAP = 5
TASK_ATTEMPTS_CAP = 3
METER_ATTEMPTS_CAP = 10
"""A final sample waits out a backend outage of about an hour at the backoff above."""
EMAIL_ATTEMPTS_CAP = 12
"""A final email waits out about 18 hours of SMTP outage at its backoff."""


class Outcome(IntEnum):
    """A child's exit code, which the parent applies to the job row it claimed."""

    SETTLED = 0
    FAILED = 1
    SNOOZE = 3


def backoff(kind: JobKind, failed_claims: int) -> timedelta:
    """Return the jittered wait after the ``failed_claims``-th failed claim.

    The wait doubles up to the cap.
    """
    base, cap = BACKOFF[kind]
    # Stop doubling once base * 2**n reaches the cap, so the timedelta never overflows.
    doublings = min(max(failed_claims - 1, 0), math.ceil(math.log2(cap / base)))
    wait: timedelta = min(base * 2**doublings, cap)
    return wait * random.uniform(1 - BACKOFF_JITTER, 1 + BACKOFF_JITTER)  # noqa: S311


class CancelTarget(NamedTuple):
    found: bool
    held: bool  # a live lease: a worker is executing it and must be told


def enqueue(
    db: Session,
    kind: JobKind,
    ref_id: uuid.UUID,
    *,
    group_key: str | None,
    wake: bool = False,
    delay: timedelta | None = None,
) -> Job:
    """Add an open job row, or with ``wake`` wake the open one due now.

    ``delay`` holds a new row back, so it is not claimable until then.

    The caller commits.
    """
    woken = None
    if wake:
        woken = db.scalar(
            update(Job)
            .where(Job.kind == kind, Job.ref_id == ref_id, Job.done_at.is_(None))
            .values(run_after=db_now())
            .returning(Job.id)
            .execution_options(synchronize_session=False)
        )
    db.info.setdefault(PENDING_KEY, set()).add(kind)
    if woken is not None:
        return db.get_one(Job, woken, populate_existing=True)
    job = Job(kind=kind, ref_id=ref_id, group_key=group_key)
    if delay is not None:
        job.run_after = db_now(delay)
    db.add(job)
    return job


def wake_waiting(db: Session, kind: JobKind, ref_ids: Select[tuple[uuid.UUID]]) -> None:
    """Make the open jobs of ``ref_ids`` that wait out a delay due now.

    Their attempts start over, so repeated wakes never use up the retries. Leased jobs
    stay as they are and no job is added. The caller commits.
    """
    db.execute(
        update(Job)
        .where(
            Job.kind == kind,
            Job.ref_id.in_(ref_ids),
            Job.done_at.is_(None),
            Job.run_after > db_now(),
            or_(Job.lease_until.is_(None), Job.lease_until <= db_now()),
        )
        .values(run_after=db_now(), attempts=0)
        .execution_options(synchronize_session=False)
    )
    db.info.setdefault(PENDING_KEY, set()).add(kind)


def renew(
    db: Session, job_id: uuid.UUID, claimed_by: uuid.UUID, lease: timedelta
) -> bool | None:
    """Extend a held lease, committed, returning the cancel flag.

    None means the job is done or another instance re-claimed it.
    """
    stmt = (
        update(Job)
        .where(
            Job.id == job_id,
            Job.claimed_by == claimed_by,
            Job.done_at.is_(None),
            Job.lease_until > db_now(),
        )
        .values(lease_until=db_now(lease))
        .returning(Job.cancel_requested)
        .execution_options(synchronize_session=False)
    )
    cancel = db.execute(stmt).scalar_one_or_none()
    db.commit()
    return None if cancel is None else bool(cancel)


def reclaim(
    db: Session, job_id: uuid.UUID, claimed_by: uuid.UUID, lease: timedelta
) -> bool:
    """Re-acquire a lapsed lease ``claimed_by`` still holds, committed.

    Fails once another instance claimed the row.
    """
    result = db.execute(
        update(Job)
        .where(Job.id == job_id, Job.claimed_by == claimed_by, Job.done_at.is_(None))
        .values(lease_until=db_now(lease))
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return bool(cast("CursorResult[Any]", result).rowcount)


def release(
    db: Session,
    job_ids: Sequence[uuid.UUID],
    claimed_by: uuid.UUID,
    *,
    handover: bool = False,
) -> int:
    """Expire leases ``claimed_by`` holds so another worker adopts them, committed.

    A ``handover`` is a graceful stop and gives the claim's attempt back, so only
    crashes count against the attempts cap.
    """
    if not job_ids:
        return 0
    values: dict[str, object] = {"lease_until": db_now()}
    if handover:
        values["attempts"] = case((Job.attempts > 0, Job.attempts - 1), else_=0)
    result = db.execute(
        update(Job)
        .where(Job.id.in_(job_ids), Job.claimed_by == claimed_by, Job.done_at.is_(None))
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return int(cast("CursorResult[Any]", result).rowcount)


def _step_aside(
    db: Session,
    job_id: uuid.UUID,
    claimed_by: uuid.UUID,
    *,
    snooze: bool,
    wait: timedelta | None = None,
) -> bool:
    row = db.execute(
        select(Job.kind, Job.attempts).where(
            Job.id == job_id, Job.claimed_by == claimed_by, Job.done_at.is_(None)
        )
    ).first()
    if row is None:
        db.rollback()
        return False
    kind, attempts = row
    values: dict[str, object] = {
        "claimed_by": None,
        "lease_until": None,
        # A run_after set during the claim is a wake, which the step aside keeps.
        "run_after": case(
            (Job.run_after.is_not(None), Job.run_after),
            else_=db_now(
                wait
                if wait is not None
                else LEASE[kind]
                if snooze
                else backoff(kind, attempts)
            ),
        ),
    }
    if snooze:
        values["attempts"] = case((Job.attempts > 0, Job.attempts - 1), else_=0)
    result = db.execute(
        update(Job)
        .where(Job.id == job_id, Job.claimed_by == claimed_by, Job.done_at.is_(None))
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return bool(cast("CursorResult[Any]", result).rowcount)


def fail(
    db: Session,
    job_id: uuid.UUID,
    claimed_by: uuid.UUID,
    *,
    wait: timedelta | None = None,
) -> bool:
    """Free ``claimed_by``'s claim on a failed job and hold it back.

    It waits out its backoff, or ``wait`` when given. Committed.
    """
    return _step_aside(db, job_id, claimed_by, snooze=False, wait=wait)


def snooze(db: Session, job_id: uuid.UUID, claimed_by: uuid.UUID) -> bool:
    """Free ``claimed_by``'s claim on a waiting job for one lease.

    Gives the attempt back. Committed.
    """
    return _step_aside(db, job_id, claimed_by, snooze=True)


def mark_done(db: Session, kind: JobKind, ref_id: uuid.UUID) -> bool:
    """Close the open job row of ``(kind, ref_id)``. The caller commits."""
    result = db.execute(
        update(Job)
        .where(Job.kind == kind, Job.ref_id == ref_id, Job.done_at.is_(None))
        .values(done_at=db_now())
        .execution_options(synchronize_session=False)
    )
    return bool(cast("CursorResult[Any]", result).rowcount)


def hold_back(db: Session, kind: JobKind, ref_id: uuid.UUID, delay: timedelta) -> None:
    """Keep the open job of ``(kind, ref_id)`` unclaimable for at least ``delay``.

    A claimed job and one already waiting longer stay as they are. The caller commits.
    """
    until = db_now(delay)
    db.execute(
        update(Job)
        .where(
            Job.kind == kind,
            Job.ref_id == ref_id,
            Job.done_at.is_(None),
            or_(Job.lease_until.is_(None), Job.lease_until <= db_now()),
            or_(Job.run_after.is_(None), Job.run_after < until),
        )
        .values(run_after=until)
        .execution_options(synchronize_session=False)
    )


def request_cancel(
    db: Session, kind: JobKind, ref_id: uuid.UUID, *, reason: str | None = None
) -> CancelTarget:
    """Flag the open job row for cancellation with `reason`. The caller commits."""
    held = and_(Job.claimed_by.is_not(None), Job.lease_until > db_now())
    row = db.execute(
        update(Job)
        .where(Job.kind == kind, Job.ref_id == ref_id, Job.done_at.is_(None))
        .values(cancel_requested=True, cancel_reason=reason)
        .returning(held)
        .execution_options(synchronize_session=False)
    ).first()
    if row is None:
        return CancelTarget(found=False, held=False)
    return CancelTarget(found=True, held=bool(row[0]))


def open_job(db: Session, kind: JobKind, ref_id: uuid.UUID) -> Job | None:
    """Return the open job row of ``(kind, ref_id)``, if any."""
    return db.scalar(
        select(Job).where(Job.kind == kind, Job.ref_id == ref_id, Job.done_at.is_(None))
    )


def prune(db: Session, older_than: timedelta = JOB_RETENTION) -> int:
    """Delete done jobs past ``older_than``. The caller commits."""
    cutoff = db_now(-older_than)
    result = db.execute(
        delete(Job)
        .where(Job.done_at < cutoff)
        .execution_options(synchronize_session=False)
    )
    return int(cast("CursorResult[Any]", result).rowcount)


def _next_job(
    kinds: Collection[JobKind], exclude: Collection[uuid.UUID] = ()
) -> Select[tuple[uuid.UUID]]:
    """Oldest due open job of ``kinds``, not in ``exclude``, with a free group.

    A `reconcile` job whose project has an unclaimed network ask goes before all
    others, as somebody waits for it.

    A run job also waits while its group has an open delivery job, so the run
    starts from the snapshot that delivery commits.
    """
    held = aliased(Job)
    group_busy = exists().where(
        held.group_key == Job.group_key,
        held.claimed_by.is_not(None),
        held.done_at.is_(None),
        held.id != Job.id,
    )
    delivery = aliased(Job)
    delivery_open = exists().where(
        Job.kind == "run",
        delivery.kind == "delivery",
        delivery.group_key == Job.group_key,
        delivery.done_at.is_(None),
    )
    asked = and_(
        Job.kind == "reconcile",
        exists().where(
            NetworkSourceVerdict.project_id == Job.ref_id,
            NetworkSourceVerdict.kind == VerdictKind.FAILED,
            NetworkSourceVerdict.transient,
            NetworkSourceVerdict.attempts == 0,
        ),
    )
    return (
        select(Job.id)
        .where(
            Job.done_at.is_(None),
            Job.kind.in_(kinds),
            ~delivery_open,
            or_(Job.lease_until.is_(None), Job.lease_until <= db_now()),
            or_(Job.run_after.is_(None), Job.run_after <= db_now()),
            ~group_busy,
            *([Job.id.not_in(exclude)] if exclude else []),
        )
        .order_by(case((asked, 0), else_=1), Job.created_at, Job.id)
        .limit(1)
    )


def claim_job(
    db: Session,
    *,
    kinds: Collection[JobKind],
    claimed_by: uuid.UUID,
    exclude: Collection[uuid.UUID] = (),
) -> Job | None:
    """Lease and commit the oldest due job of ``kinds`` to ``claimed_by``.

    ``db`` must have no transaction begun, a SQLite claim takes the write lock up
    front. The returned row is detached with its values loaded, so reading it never
    begins a transaction.
    """
    sqlite = db.get_bind().dialect.name == "sqlite"
    begin_write(db)
    candidate = _next_job(kinds, exclude)
    if not sqlite:
        candidate = for_update_skip_locked(candidate)
    stmt = (
        update(Job)
        .where(
            Job.id == candidate.scalar_subquery() if sqlite else Job.id.in_(candidate)
        )
        .values(
            claimed_by=claimed_by,
            lease_until=case(
                *[(Job.kind == kind, db_now(lease)) for kind, lease in LEASE.items()]
            ),
            attempts=Job.attempts + 1,
            run_after=None,
        )
        .returning(Job)
        .execution_options(synchronize_session=False, populate_existing=True)
    )
    try:
        job = db.execute(stmt).scalars().one_or_none()
        if job is not None:
            db.expunge(job)
        db.commit()
    except IntegrityError:
        db.rollback()
        return None
    return job
