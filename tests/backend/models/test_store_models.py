"""Store sweep and collector schema: pending uploads and sweep locks."""

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.database import SweepLock
from pypsa_app.backend.models import (
    Project,
    Run,
    StorePendingUpload,
)
from tests.support.workdir import add_live_run


def _run(db: Session) -> Run:
    project = Project(name="p")
    db.add(project)
    db.commit()
    return add_live_run(db, project)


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


def test_sweep_locks_distinct() -> None:
    keys = [m.value for m in SweepLock.__members__.values()]
    assert len(set(keys)) == len(keys)
    assert SweepLock.STORE_GC in keys
    assert SweepLock.SITE_SWEEP in keys
