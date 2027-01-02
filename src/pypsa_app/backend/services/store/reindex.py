"""Rebuild cache pointers and snapshot versions from the bucket's index objects.

Recovers a wiped database. Idempotent: an index object whose row exists is left
alone. A snapshot index is written before its database commit, so an index
object without a row is adopted as a version and counted, never an error.
Retention deletes the index object with the row, so dropped versions stay dropped.
An index whose blobs are missing from the bucket, a chunked blob's parts included,
is reported as incomplete and not restored. The pass holds the collector's lock
and refuses to start while it is taken.
"""

import re
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.database import SweepLock, new_session, try_advisory_xact_lock
from pypsa_app.backend.errors import ConflictError, UnprocessableError
from pypsa_app.backend.models import (
    Project,
    Run,
    SnapshotCause,
    SnapshotEntryKind,
    StoreName,
    StoreNamespace,
    StorePointer,
    StoreSnapshot,
    StoreSnapshotEntry,
    StoreTier,
)
from pypsa_app.backend.services.store import index, snapshots
from runner import checkpoint

if TYPE_CHECKING:
    from pypsa_app.backend.bucket.client import Bucket

_POINTERS = "index/pointers/"
_SNAPSHOT_KEY = re.compile(
    r"^projects/(?P<project>[^/]+)/snapshots/(?P<version>\d{10})\.json$"
)


@dataclass
class ReindexReport:
    """What a reindex did: rows created and the index objects it could not place."""

    pointers: int = 0
    snapshots: int = 0
    projects_updated: int = 0
    orphans: list[str] = field(default_factory=list)
    unparseable: list[str] = field(default_factory=list)
    incomplete: list[str] = field(default_factory=list)


def _known_runs(db: Session, run_ids: set[uuid.UUID]) -> set[uuid.UUID]:
    if not run_ids:
        return set()
    return set(db.scalars(select(Run.id).where(Run.id.in_(run_ids))))


def _parts_present(bucket: "Bucket", digests: set[str | None]) -> bool:
    """Whether every chunked blob among these has each part at its recorded size.

    A blob stored as a single object, or not at all, passes: the size check
    covers it. A chunk list outlives a lost part, and a reader then fails.
    """
    for digest in sorted(d for d in digests if d is not None):
        if bucket.head(digest) is not None:
            continue
        chunks = bucket.chunk_list(digest)
        if chunks is not None and any(
            bucket.head(p.hash) != p.size for p in set(chunks.parts)
        ):
            return False
    return True


def _restore_pointers(db: Session, bucket: "Bucket", report: ReindexReport) -> None:
    for obj in bucket.list_objects(_POINTERS):
        tier, _, rest = obj.key.removeprefix(_POINTERS).partition("/")
        data = bucket.get_bytes(obj.key)
        try:
            if data is None or not rest.endswith(".json"):
                raise ValueError(obj.key)  # noqa: TRY301
            doc = index.parse_pointer_index(data)
            if (doc.tier, doc.key) != (tier, rest.removesuffix(".json")):
                raise ValueError(obj.key)  # noqa: TRY301
            StoreTier(doc.tier)
        except ValueError:
            report.unparseable.append(obj.key)
            continue
        name = StoreName.name == doc.key
        if db.scalar(select(StoreName).where(StoreName.tier == doc.tier, name)):
            continue
        if any(
            bucket.head_blob(f.hash) != f.size for f in doc.files
        ) or not _parts_present(bucket, {f.hash for f in doc.files}):
            report.incomplete.append(obj.key)
            continue
        checkpoint("store.reindex.pointer_checked")
        runs = _known_runs(db, {doc.run_id} if doc.run_id else set())
        try:
            # A publisher may commit the same name meanwhile, its row stands.
            with db.begin_nested():
                db.add(StoreName(tier=StoreTier(doc.tier), name=doc.key))
                db.add_all(
                    StorePointer(
                        tier=StoreTier(doc.tier),
                        key=doc.key if f.path == "" else f"{doc.key}/{f.path}",
                        hash=f.hash,
                        size=f.size,
                        producer_run_id=doc.run_id if doc.run_id in runs else None,
                        created_at=doc.created_at,
                    )
                    for f in doc.files
                )
        except IntegrityError:
            db.commit()
            continue
        db.commit()
        report.pointers += 1


def _insert_snapshot(
    db: Session,
    doc: index.SnapshotDoc,
    cause: SnapshotCause,
    kinds: list[SnapshotEntryKind],
) -> None:
    runs = _known_runs(db, {doc.run_id} if doc.run_id else set())
    run_id = doc.run_id if doc.run_id in runs else None
    snapshot = StoreSnapshot(
        project_id=doc.project_id,
        version=doc.version,
        bundle_hash=doc.bundle_hash,
        refs_digest=doc.refs_digest,
        origin_url=doc.origin_url,
        pinned_ref=doc.pinned_ref,
        git_sha=doc.git_sha,
        tracked_links=doc.tracked_links,
        base_version=doc.base_version,
        run_id=run_id,
        cause=cause,
        created_at=doc.created_at,
    )
    db.add(snapshot)
    db.flush()
    db.add_all(
        StorePointer(
            tier=StoreTier.PUBLIC,
            namespace=StoreNamespace.SNAPSHOT,
            snapshot_id=snapshot.id,
            key=f.path,
            hash=f.hash,
            size=f.size,
            mtime_ns=f.mtime_ns,
            mode=f.mode,
            tracked=f.tracked,
            producer_run_id=run_id,
            created_at=doc.created_at,
        )
        for f in doc.files
    )
    db.add_all(
        StoreSnapshotEntry(
            snapshot_id=snapshot.id,
            path=e.path,
            kind=kind,
            target=e.target,
            mtime_ns=e.mtime_ns,
            mode=e.mode,
        )
        for e, kind in zip(doc.entries, kinds, strict=True)
    )


def _restore_one(
    db: Session,
    bucket: "Bucket",
    key: str,
    doc: index.SnapshotDoc,
    cause: SnapshotCause,
    kinds: list[SnapshotEntryKind],
    report: ReindexReport,
) -> None:
    """Restore one index under its project's row lock, committing or rolling back."""
    snapshots.lock_project(db, doc.project_id)
    exists = db.scalar(
        select(StoreSnapshot.id).where(
            StoreSnapshot.project_id == doc.project_id,
            StoreSnapshot.version == doc.version,
        )
    )
    if exists is not None:
        db.commit()
        return
    try:
        snapshots._check_blobs(db, bucket, doc.files, doc.bundle_hash)  # noqa: SLF001
        digests = {doc.bundle_hash, *(f.hash for f in doc.files)}
        complete = _parts_present(bucket, digests)
    except UnprocessableError:
        complete = False
    if not complete:
        db.rollback()
        report.incomplete.append(key)
        return
    try:
        with db.begin_nested():
            _insert_snapshot(db, doc, cause, kinds)
    except IntegrityError:
        db.commit()  # a writer committed this version meanwhile, its row stands
        return
    db.commit()
    report.snapshots += 1


def _restore_snapshots(db: Session, bucket: "Bucket", report: ReindexReport) -> None:
    project_ids = set(db.scalars(select(Project.id)))
    touched: set[uuid.UUID] = set()
    for obj in bucket.list_objects("projects/"):
        match = _SNAPSHOT_KEY.match(obj.key)
        if match is None:
            continue
        data = bucket.get_bytes(obj.key)
        try:
            if data is None:
                raise ValueError(obj.key)  # noqa: TRY301
            doc = index.parse_snapshot_index(data)
            cause = SnapshotCause(doc.cause)
            kinds = [SnapshotEntryKind(e.kind) for e in doc.entries]
            if (str(doc.project_id), doc.version) != (
                match["project"],
                int(match["version"]),
            ):
                raise ValueError(obj.key)  # noqa: TRY301
        except ValueError:
            report.unparseable.append(obj.key)
            continue
        if doc.project_id not in project_ids:
            report.orphans.append(obj.key)
            continue
        touched.add(doc.project_id)
        _restore_one(db, bucket, obj.key, doc, cause, kinds, report)
    for project_id in touched:
        project = snapshots.lock_project(db, project_id)
        newest = max(
            db.scalars(
                select(StoreSnapshot.version).where(
                    StoreSnapshot.project_id == project_id
                )
            ),
            default=None,
        )
        checkpoint("store.reindex.newest_read")
        db.refresh(project)  # a publisher's head, read again before comparing
        head = project.snapshot_version
        if newest is not None and (head is None or newest > head):
            project.snapshot_version = newest
            report.projects_updated += 1
        db.commit()


def reindex(db: Session, bucket: "Bucket") -> ReindexReport:
    """Rebuild pointers and snapshots from ``bucket``.

    Point each project at its newest version, never lowering one.

    Holds the collector's lock on a session of its own across both phases and
    raises ConflictError at once when another process holds it.
    """
    report = ReindexReport()
    with new_session() as lock_db:
        if not try_advisory_xact_lock(lock_db, SweepLock.STORE_GC):
            msg = "the garbage collector is running; try again when it has finished"
            raise ConflictError(msg)
        _restore_pointers(db, bucket, report)
        _restore_snapshots(db, bucket, report)
    return report
