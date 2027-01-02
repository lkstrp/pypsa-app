"""Retention, the cache-pointer cap and the bucket garbage collector.

Three steps, each on its own session, run in this order by the worker: retention
drops snapshot versions, the cap drops cache pointers, and the collector deletes
the blobs nothing names any more.

The collector never deletes a blob it has not seen unreachable for the grace and
whose bucket object is not older than the grace too. It re-reads the mark just
before deleting, so a commit that landed during the pass saves its blobs.
"""

import logging
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import Select, delete, func, select
from sqlalchemy.orm import Session

from pypsa_app.backend.bucket import bucket
from pypsa_app.backend.bucket.client import Bucket, BucketUnavailableError
from pypsa_app.backend.models import (
    Project,
    Run,
    RunInput,
    RunLogSegment,
    SnapshotCause,
    StoreGcCandidate,
    StoreNamespace,
    StorePointer,
    StoreSnapshot,
    StudyRun,
)
from pypsa_app.backend.services.store import index
from pypsa_app.backend.services.store.pending import (
    digest_pending_live,
    expire_pending,
    live_pending_digests,
    may_commit,
)
from pypsa_app.backend.settings import settings
from runner import checkpoint
from runner.contentstore import is_digest

if TYPE_CHECKING:
    import uuid

logger = logging.getLogger(__name__)

_OBJECTS = "objects/"
_CHUNKS = "chunks/"


@dataclass(frozen=True)
class RetentionResult:
    """Snapshot versions dropped, and their index objects the bucket refused to drop."""

    snapshots: int = 0
    index_failures: int = 0


@dataclass(frozen=True)
class CapResult:
    """Cache pointers dropped to fit the cap."""

    pointers: int = 0
    bytes: int = 0


@dataclass(frozen=True)
class CollectResult:
    """One collector pass: blobs deleted, newly marked, and spared."""

    deleted: int = 0
    candidates: int = 0
    revived: int = 0


def apply_retention(db: Session, now: datetime) -> RetentionResult:
    """Drop the snapshot versions no retention rule keeps, rows and index objects.

    Kept: each project's current version, pinned ones, the newest
    ``store.retention_runs`` run versions per project and every other version
    newer than ``store.retention_days``. A live run (one that may still commit)
    holds every version from the newest one created at or before its start, since
    that is the base it may commit against.
    """
    cutoff = now - timedelta(days=settings.store.retention_days)
    rows = db.execute(
        select(
            StoreSnapshot.id,
            StoreSnapshot.project_id,
            StoreSnapshot.version,
            StoreSnapshot.cause,
            StoreSnapshot.pinned,
            StoreSnapshot.created_at,
        ).order_by(StoreSnapshot.project_id, StoreSnapshot.version.desc())
    ).all()
    checkpoint("store.gc.retention_rows_read")
    # Rows before heads, as a publish writes both in one transaction.
    current: dict[uuid.UUID, int | None] = dict(  # ty: ignore[no-matching-overload]
        db.execute(select(Project.id, Project.snapshot_version)).all()
    )
    anchors = _live_run_anchors(db, now)
    run_seen: dict[uuid.UUID, int] = {}
    held: dict[uuid.UUID, int] = {}
    for project_id, anchor in anchors.items():
        at_or_before = [
            r[2] for r in rows if r[1] == project_id and r[5] <= anchor
        ]  # rows are newest version first
        held[project_id] = at_or_before[0] if at_or_before else 0
    doomed: list[tuple[uuid.UUID, uuid.UUID, int]] = []
    for snap_id, project_id, version, cause, pinned, created_at in rows:
        keep = pinned or current.get(project_id) == version
        keep = keep or version >= held.get(project_id, version + 1)
        if cause == SnapshotCause.RUN:
            run_seen[project_id] = run_seen.get(project_id, 0) + 1
            keep = keep or run_seen[project_id] <= settings.store.retention_runs
        else:
            keep = keep or created_at >= cutoff
        if not keep:
            doomed.append((snap_id, project_id, version))
    if not doomed:
        return RetentionResult()
    # The index object goes first and the rows only once it is gone, so a
    # refused delete keeps the version for the next pass instead of leaving an
    # index that reindex would adopt.
    store = bucket()
    ids: list[uuid.UUID] = []
    failures = 0
    for snap_id, project_id, version in doomed:
        if store is not None:
            try:
                store.delete_keys([index.snapshot_index_key(project_id, version)])
            except BucketUnavailableError:
                failures += 1
                logger.warning(
                    "Could not delete the index of snapshot %s v%d",
                    project_id,
                    version,
                )
                continue
        ids.append(snap_id)
    if ids:
        db.execute(delete(StorePointer).where(StorePointer.snapshot_id.in_(ids)))
        db.execute(delete(StoreSnapshot).where(StoreSnapshot.id.in_(ids)))
        db.commit()
    return RetentionResult(len(ids), failures)


def _live_run_anchors(db: Session, now: datetime) -> "dict[uuid.UUID, datetime]":
    """Per project, the creation of its oldest run that may still commit.

    A run reads its base version while restoring, before ``started_at`` is set,
    so ``created_at`` is the anchor that is always before that read.
    """
    anchors: dict[uuid.UUID, datetime] = {}
    for project_id, status, delivery, completed, started, created in db.execute(
        select(
            Run.project_id,
            Run.status,
            Run.delivery,
            Run.completed_at,
            Run.started_at,
            Run.created_at,
        )
    ):
        if not may_commit(status, completed, now, delivery=delivery):
            continue
        began = created or started or datetime.min.replace(tzinfo=None)  # noqa: DTZ901 naive column
        if project_id not in anchors or began < anchors[project_id]:
            anchors[project_id] = began
    return anchors


def _delete_cache_pointer(db: Session, name: str) -> None:
    """Drop the rows of one cache pointer name. The name stays bound to its files."""
    db.execute(
        delete(StorePointer).where(
            StorePointer.namespace == StoreNamespace.CACHE,
            (StorePointer.key == name)
            | StorePointer.key.startswith(f"{name}/", autoescape=True),
        )
    )


def apply_cache_cap(db: Session) -> CapResult:
    """Drop least recently used cache pointers until their bytes fit the cap.

    A blob counts once, and its bytes are freed with the last name holding it.
    """
    cap = settings.store.cache_cap_bytes
    if cap is None:
        return CapResult()
    used_at = func.coalesce(StorePointer.last_used_at, StorePointer.created_at)
    rows = db.execute(
        select(
            StorePointer.key,
            StorePointer.tier,
            StorePointer.hash,
            StorePointer.size,
            used_at,
        )
        .where(StorePointer.namespace == StoreNamespace.CACHE)
        .order_by(used_at)
    ).all()
    sizes = {r.hash: r.size for r in rows}
    total = sum(sizes.values())
    if total <= cap:
        return CapResult()
    # A name's files go together, at the name's most recent use.
    names: dict[tuple[str, str], list[tuple[datetime, str]]] = {}
    for key, tier, digest, _, used in rows:
        names.setdefault((tier.value, key.split("/", 1)[0]), []).append((used, digest))
    order = sorted(names.items(), key=lambda kv: max(u for u, _ in kv[1]))
    holders = Counter(d for files in names.values() for d in {d for _, d in files})
    # Index first, rows after, as in retention. A refused delete keeps the name.
    store = bucket()
    gone = 0
    freed = 0
    for (tier, name), files in order:
        if total <= cap:
            break
        if store is not None:
            try:
                store.delete_keys([index.pointer_index_key(tier, name)])
            except BucketUnavailableError:
                logger.warning("Could not delete the index of cache pointer %s", name)
                continue
        _delete_cache_pointer(db, name)
        held = {d for _, d in files}
        holders.subtract(held)
        size = sum(sizes[d] for d in held if not holders[d])
        total -= size
        freed += size
        gone += 1
    db.commit()
    return CapResult(gone, freed)


def _naive_utc(value: datetime) -> datetime:
    return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo else value


def _digest_of(key: str, prefix: str) -> str | None:
    """Return the digest a listed key names, None for anything not shaped like one."""
    digest = key.removeprefix(prefix)
    return digest if is_digest(digest) else None


def _cited_inputs(column: Any) -> Select:
    """``column`` of the hashed inputs of runs a study cites."""
    return (
        select(column)
        .join(StudyRun, StudyRun.run_id == RunInput.run_id)
        .where(RunInput.hash.is_not(None))
    )


def _mark(
    db: Session, bucket: Bucket, now: datetime, present: set[str], chunked: set[str]
) -> set[str]:
    """Every digest something retained names, with the parts of marked chunk lists.

    ``present`` is the digests in the bucket, ``chunked`` those with a chunk list.
    """
    marked: set[str] = set(db.scalars(select(StorePointer.hash).distinct()))
    marked.update(
        h for h in db.scalars(select(StoreSnapshot.bundle_hash).distinct()) if h
    )
    marked.update(h for h in db.scalars(select(Run.log_hash).distinct()) if h)
    marked.update(db.scalars(select(RunLogSegment.digest).distinct()))
    marked.update(db.scalars(_cited_inputs(RunInput.hash).distinct()))
    expire_pending(db, now)
    # Announced digests nobody uploaded would only cost memory.
    marked.update(d for d in live_pending_digests(db, now) if d in present)
    for digest in marked & chunked:
        chunks = bucket.chunk_list(digest)
        if chunks is not None:
            marked.update(part.hash for part in chunks.parts)
    return marked


def collect(db: Session, bucket: Bucket, now: datetime) -> CollectResult:
    """Delete bucket blobs nothing names, after the grace.

    A digest found unreachable gets a candidate row, its grace running from that
    pass. It is deleted only once the candidate is older than
    ``store.gc_grace_seconds`` and so is its bucket object, and only if a fresh
    read of the mark still leaves it unreachable.
    """
    grace = timedelta(seconds=settings.store.gc_grace_seconds)
    horizon = now - grace
    objects = {
        d: _naive_utc(o.last_modified)
        for o in bucket.list_objects(_OBJECTS)
        if (d := _digest_of(o.key, _OBJECTS))
    }
    chunk_lists = {
        d: _naive_utc(o.last_modified)
        for o in bucket.list_objects(_CHUNKS)
        if (d := _digest_of(o.key, _CHUNKS))
    }
    present = objects.keys() | chunk_lists.keys()

    marked = _mark(db, bucket, now, present, set(chunk_lists))
    unreachable = present - marked
    known = {
        row.digest: row.first_unreachable_at
        for row in db.scalars(select(StoreGcCandidate))
    }
    revived = {d for d in known if d in marked or d not in present}
    if revived:
        db.execute(delete(StoreGcCandidate).where(StoreGcCandidate.digest.in_(revived)))
    fresh = unreachable - known.keys()
    for digest in sorted(fresh):
        db.add(StoreGcCandidate(digest=digest, first_unreachable_at=now))
    db.commit()

    def old(digest: str) -> bool:
        stamps = [t for t in (objects.get(digest), chunk_lists.get(digest)) if t]
        return all(t < horizon for t in stamps)

    due = {
        d
        for d, first in known.items()
        if d in unreachable and first < horizon and old(d)
    }
    deleted = _delete_due(db, bucket, now, due, chunk_lists, objects)
    return CollectResult(deleted, len(fresh), len(revived))


def _named(db: Session, digest: str, now: datetime) -> bool:
    """Whether anything retained names ``digest`` right now, by targeted queries."""
    return (
        db.scalar(select(StorePointer.id).where(StorePointer.hash == digest).limit(1))
        is not None
        or db.scalar(
            select(StoreSnapshot.id).where(StoreSnapshot.bundle_hash == digest).limit(1)
        )
        is not None
        or db.scalar(select(Run.id).where(Run.log_hash == digest).limit(1)) is not None
        or db.scalar(
            select(RunLogSegment.id).where(RunLogSegment.digest == digest).limit(1)
        )
        is not None
        or db.scalar(_cited_inputs(RunInput.id).where(RunInput.hash == digest).limit(1))
        is not None
        or digest_pending_live(db, digest, now)
    )


class _ChunkedParts:
    """How many chunk lists in the bucket name each part, counted once per pass."""

    def __init__(self, bucket: Bucket) -> None:
        self._parts: dict[str, frozenset[str]] = {}
        self._refs: Counter[str] = Counter()
        for o in bucket.list_objects(_CHUNKS):
            if not (d := _digest_of(o.key, _CHUNKS)):
                continue
            chunks = bucket.chunk_list(d)
            parts = frozenset(
                p.hash for p in (chunks.parts if chunks is not None else ())
            )
            self._parts[d] = parts
            self._refs.update(parts)

    def named_by_others(self, digest: str, part: str) -> bool:
        """Whether a chunk list other than ``digest``'s names ``part``."""
        own = part in self._parts.get(digest, frozenset())
        return self._refs[part] > own


def _lock_candidates(db: Session, digests: Iterable[str]) -> set[str]:
    """Lock the candidate rows of ``digests`` in digest order, returning those found.

    The commit paths claim their digests in the same order (``claim_digests``), so
    the two never wait on each other in a cycle.
    """
    return set(
        db.scalars(
            select(StoreGcCandidate.digest)
            .where(StoreGcCandidate.digest.in_(set(digests)))
            .order_by(StoreGcCandidate.digest)
            .with_for_update()
        )
    )


def _delete_due(
    db: Session,
    bucket: Bucket,
    now: datetime,
    due: set[str],
    chunk_lists: dict[str, datetime],
    objects: dict[str, datetime],
) -> int:
    """Delete each due digest after re-reading whether anything names it.

    Each digest is locked with its part rows, skipped if a commit claimed it, then
    read again and deleted under the lock, so a commit naming it either lands first
    or waits and finds the blob missing. A part is kept while any chunk list names it.
    """
    if not due:
        return 0
    horizon = now - timedelta(seconds=settings.store.gc_grace_seconds)
    parts_named = _ChunkedParts(bucket)
    deleted = 0
    for digest in sorted(due):
        chunks = bucket.chunk_list(digest) if digest in chunk_lists else None
        # A part goes with its chunk list only once it is due itself.
        part_digests = [
            p.hash
            for p in (chunks.parts if chunks is not None else ())
            if p.hash in due
            and not parts_named.named_by_others(digest, p.hash)
            and objects.get(p.hash, horizon) < horizon
        ]
        checkpoint("store.gc.digest_before_lock")
        locked = _lock_candidates(db, [digest, *part_digests])
        if digest not in locked:
            db.rollback()  # a commit claimed it, or an earlier digest deleted it
            continue
        if _named(db, digest, now):
            db.execute(
                delete(StoreGcCandidate).where(StoreGcCandidate.digest == digest)
            )
            db.commit()
            continue
        keys: list[str] = []
        if digest in objects and not parts_named.named_by_others(digest, digest):
            keys.append(f"{_OBJECTS}{digest}")
        if digest in chunk_lists:
            keys.append(f"{_CHUNKS}{digest}")
        if not keys:
            # Named by a chunk list still in the bucket, kept as a candidate.
            db.rollback()
            continue
        try:
            bucket.delete_keys(keys)
        except BucketUnavailableError:
            logger.warning("Could not delete blob %s", digest)
            db.rollback()
            continue
        deleted += 1
        db.execute(delete(StoreGcCandidate).where(StoreGcCandidate.digest == digest))
        parts = [
            f"{_OBJECTS}{p}"
            for p in part_digests
            if p in locked and not _named(db, p, now)
        ]
        if parts:
            # Parts go after the chunk list, so a refused delete never strands it.
            try:
                bucket.delete_keys(parts)
            except BucketUnavailableError:
                logger.warning("Could not delete the parts of %s", digest)
        db.commit()
    return deleted
