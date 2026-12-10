"""Store sweep and collector schema: pending uploads, GC candidates, new columns."""

import uuid

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.database import SweepLock
from pypsa_app.backend.models import (
    Project,
    Run,
    SnapshotCause,
    StoreGcCandidate,
    StoreNamespace,
    StorePendingUpload,
    StorePointer,
    StoreSnapshot,
    StoreTier,
)


def _run(db: Session) -> Run:
    project = Project(name="p")
    db.add(project)
    db.commit()
    run = Run(id=uuid.uuid4(), project_id=project.id, workflow="wf")
    db.add(run)
    db.commit()
    return run


def test_pending_upload_unique_and_cascade(db: Session) -> None:
    run = _run(db)
    db.add(StorePendingUpload(digest="a" * 64, run_id=run.id))
    db.commit()
    row = db.query(StorePendingUpload).one()
    assert row.created_at is not None
    db.add(StorePendingUpload(digest="a" * 64, run_id=run.id))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
    db.delete(db.get(Run, run.id))
    db.commit()
    assert db.query(StorePendingUpload).count() == 0


def test_gc_candidate_roundtrip(db: Session) -> None:
    db.add(StoreGcCandidate(digest="b" * 64))
    db.commit()
    assert db.get(StoreGcCandidate, "b" * 64).first_unreachable_at is not None


def test_new_columns_default(db: Session) -> None:
    run = _run(db)
    assert run.log_hash is None
    snap = StoreSnapshot(
        project_id=run.project_id, version=1, base_version=0, cause=SnapshotCause.RUN
    )
    ptr = StorePointer(
        tier=StoreTier.PUBLIC,
        namespace=StoreNamespace.CACHE,
        key="k",
        hash="c" * 64,
        size=1,
    )
    db.add_all([snap, ptr])
    db.commit()
    assert snap.pinned is False
    assert ptr.last_used_at is None


def test_sweep_locks_distinct() -> None:
    keys = [m.value for m in SweepLock]
    assert len(set(keys)) == len(keys)
    assert SweepLock.STORE_GC in keys
    assert SweepLock.SITE_SWEEP in keys
