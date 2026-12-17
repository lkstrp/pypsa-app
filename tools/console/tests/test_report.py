"""Tests for the batch manifest."""

from __future__ import annotations

from pathlib import Path

from console.evals.records import start_batch
from console.evals.report import BatchManifest, now
from console.store.batches import BatchStore
from console.store.db import open_db


def test_manifest_round_trips_through_the_batch_row() -> None:
    manifest = BatchManifest(
        batch="b",
        started_at=now(),
        kinds=["concept"],
    )
    db = open_db(Path(":memory:"))
    store = BatchStore(db)
    start_batch(store, manifest)
    row = store.batch_row("b")
    db.close()
    assert row is not None
    assert BatchManifest.model_validate_json(row.manifest) == manifest
