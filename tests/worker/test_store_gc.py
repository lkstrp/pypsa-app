"""The collector's tick phase: gated on the bucket and paced by its interval."""

from __future__ import annotations

import hashlib
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import StoreGcCandidate, StoreGcState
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


def test_phase_collects_and_is_paced_by_the_time_in_the_database(
    db: Session, bkt: Bucket
) -> None:
    """Another worker process reads the same record, so it skips the pass too."""
    settings_override(
        mode="server", store={"gc_interval_seconds": 3600, "gc_grace_seconds": 3600}
    )
    digest = _orphan(bkt)

    first = store_gc.store_gc()
    assert first.ran is True
    assert first.collected.candidates == 1
    assert [c.digest for c in db.query(StoreGcCandidate)] == [digest]
    assert store_gc.store_gc().ran is False

    state = db.query(StoreGcState).one()
    state.last_pass_at -= timedelta(seconds=7200)
    db.commit()
    assert store_gc.store_gc().ran is True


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


def test_the_pass_is_stamped_while_it_runs(
    db: Session, bkt: Bucket, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings_override(mode="server", store={"gc_interval_seconds": 3600})
    seen = []

    def look(*_args: object) -> None:
        with new_session() as other:
            seen.append(other.get(StoreGcState, 1) is not None)
        msg = "stop here"
        raise RuntimeError(msg)

    monkeypatch.setattr(bkt, "list_objects", look)
    with pytest.raises(RuntimeError):
        store_gc.store_gc()

    assert seen == [True]
