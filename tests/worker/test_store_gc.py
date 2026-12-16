"""The collector's tick phase: gated on the bucket and paced by its interval."""

from __future__ import annotations

import hashlib
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.models import StoreGcCandidate, StoreGcState
from pypsa_app.backend.models.base import utcnow
from pypsa_app.worker import store_gc
from tests.support.hubstore import hub_bucket
from tests.support.settings import settings_override

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session

    from pypsa_app.backend.bucket.client import Bucket


@pytest.fixture
def bkt(monkeypatch: pytest.MonkeyPatch) -> Iterator[Bucket]:
    yield from hub_bucket(monkeypatch)


def _orphan(bkt: Bucket) -> str:
    digest = hashlib.sha256(b"orphan").hexdigest()
    bkt.put_bytes(f"objects/{digest}", b"orphan")
    return digest


def test_phase_does_nothing_without_a_bucket() -> None:
    settings_override(mode="local")

    assert store_gc.store_gc().ran is False


def test_phase_collects_and_is_paced_by_the_interval(db: Session, bkt: Bucket) -> None:
    settings_override(
        mode="server", store={"gc_interval_seconds": 3600, "gc_grace_seconds": 3600}
    )
    digest = _orphan(bkt)

    first = store_gc.store_gc()
    assert first.ran is True
    assert first.collected.candidates == 1
    assert [c.digest for c in db.query(StoreGcCandidate)] == [digest]

    assert store_gc.store_gc().ran is False

    settings_override(store={"gc_interval_seconds": 0})
    assert store_gc.store_gc().ran is True


def test_pacing_is_recorded_in_the_database_not_the_process(
    db: Session, bkt: Bucket
) -> None:
    """Another worker process reads the same record, so it skips the pass too."""
    settings_override(
        mode="server", store={"gc_interval_seconds": 3600, "gc_grace_seconds": 3600}
    )
    assert store_gc.store_gc().ran is True

    state = db.query(StoreGcState).one()
    assert state.last_pass_at is not None
    assert store_gc.store_gc().ran is False

    state.last_pass_at = utcnow() - timedelta(seconds=7200)
    db.commit()
    assert store_gc.store_gc().ran is True


def test_phase_deletes_only_after_the_grace(db: Session, bkt: Bucket) -> None:
    settings_override(
        mode="server", store={"gc_interval_seconds": 0, "gc_grace_seconds": 3600}
    )
    digest = _orphan(bkt)
    row_age = utcnow() - timedelta(days=2)
    db.add(StoreGcCandidate(digest=digest, first_unreachable_at=row_age))
    db.commit()

    # The candidate is old but the object, just uploaded, is inside the grace.
    store_gc.store_gc()

    assert bkt.head(digest) is not None


def test_a_failing_pass_still_waits_for_the_interval(
    db: Session, bkt: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings_override(
        mode="server", store={"gc_interval_seconds": 3600, "gc_grace_seconds": 3600}
    )

    def _down(*_a: object, **_k: object) -> None:
        msg = "bucket outage"
        raise RuntimeError(msg)

    with monkeypatch.context() as m:
        m.setattr(bkt, "list_objects", _down)
        with pytest.raises(RuntimeError):
            store_gc.store_gc()

    assert store_gc.store_gc().ran is False
