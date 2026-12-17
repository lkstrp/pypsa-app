"""The schedules and settings store, and the batch state columns."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError

from console.evals.pricing import ModelPrice
from console.evals.records import start_batch
from console.evals.report import BatchManifest
from console.store.batches import BatchRequest, BatchStore
from console.store.db import StoreError, open_db
from console.store.schedules import ScheduleIn, ScheduleStore, Settings

if TYPE_CHECKING:
    from pathlib import Path

T0 = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)


def _new(**overrides: object) -> ScheduleIn:
    data: dict[str, object] = {"name": "t", "schedule": "0 2 * * *"}
    data.update(overrides)
    return ScheduleIn.model_validate(data)


def test_a_store_file_from_before_the_migrations_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE batches (batch TEXT PRIMARY KEY, manifest TEXT)")
    conn.commit()
    conn.close()

    with pytest.raises(StoreError, match="was not created by this console version"):
        open_db(path)


def test_schedule_crud(tmp_path: Path) -> None:
    db = open_db(tmp_path / "c.db")
    store = ScheduleStore(db)
    made = store.create(_new(tier="regression", only_names="a,b"))
    assert made.id > 0
    assert made.enabled is False
    assert store.get(made.id) == made
    assert [t.id for t in store.list()] == [made.id]

    updated = store.update(made.id, _new(tier="capability", enabled=True))
    assert updated is not None
    assert updated.tier == "capability"
    assert updated.enabled is True
    assert updated.updated_at >= made.updated_at
    assert store.update(999, _new()) is None

    store.set_last(made.id, "b1", "running")
    got = store.get(made.id)
    assert got is not None
    assert (got.last_batch, got.last_state) == ("b1", "running")

    assert store.delete(made.id) is True
    assert store.delete(made.id) is False
    assert store.get(made.id) is None


def test_validators() -> None:
    with pytest.raises(ValidationError):
        _new(until="never")
    with pytest.raises(ValidationError):
        _new(schedule=None)
    with pytest.raises(ValidationError):
        _new(token_cap=0)


def test_seed_defaults_once(tmp_path: Path) -> None:
    db = open_db(tmp_path / "c.db")
    store = ScheduleStore(db)
    assert store.seed_defaults() is True
    names = {t.name: t for t in store.list()}
    assert set(names) == {"regression nightly", "capability weekly"}
    nightly = names["regression nightly"]
    assert (nightly.tier, nightly.trials, nightly.until, nightly.reuse) == (
        "regression",
        None,
        "bundle",
        True,
    )
    assert nightly.schedule == "0 2 * * *"
    assert nightly.enabled is False
    assert names["capability weekly"].trials == 1
    assert names["capability weekly"].schedule == "0 3 * * 0"
    assert store.seed_defaults() is False
    for schedule in store.list():
        store.delete(schedule.id)
    assert store.seed_defaults() is False
    assert store.list() == []


MODELS = ("sim-m", "judge-m")


def _rate(value: float) -> ModelPrice:
    return ModelPrice(input=value, output=2, cache_read=0.1, cache_write=1.5)


def test_settings_round_trip(tmp_path: Path) -> None:
    db = open_db(tmp_path / "c.db")
    store = ScheduleStore(db)
    assert store.settings(MODELS) == Settings(prices={"sim-m": None, "judge-m": None})
    wanted = Settings(
        k=3,
        threshold=0.8,
        prices={"sim-m": _rate(1), "judge-m": _rate(3)},
    )
    store.put_settings(wanted, MODELS)
    assert store.settings(MODELS) == wanted
    with pytest.raises(ValidationError):
        Settings(threshold=1.5)


def test_settings_drop_models_outside_the_pair_on_save(tmp_path: Path) -> None:
    db = open_db(tmp_path / "c.db")
    store = ScheduleStore(db)
    old = Settings(prices={"sim-m": _rate(1), "old-m": _rate(9), "other": _rate(8)})
    store.put_settings(old, ("sim-m", "old-m", "other"))
    assert store.settings(MODELS).prices == {"sim-m": _rate(1), "judge-m": None}
    store.put_settings(store.settings(MODELS), MODELS)
    assert set(store.settings(("old-m", "other")).prices.values()) == {None}


def test_enqueue_then_start_keeps_state_and_schedule(tmp_path: Path) -> None:
    db = open_db(tmp_path / "c.db")
    store = BatchStore(db)
    store.enqueue("b1", BatchRequest(schedule_id=7, aa=True), T0, "{}")
    [row] = store.batch_rows()
    assert (row.state, row.schedule_id, row.aa) == ("queued", 7, True)
    assert row.queued_at == T0

    store.set_state("b1", "running")
    start_batch(store, BatchManifest(batch="b1", started_at=T0, aa=True))
    row = store.batch_row("b1")
    assert row is not None
    assert (row.state, row.schedule_id, row.aa) == ("running", 7, True)
    assert BatchManifest.model_validate_json(row.manifest).aa is True

    store.finish_batch("b1", T0 + timedelta(hours=1))
    row = store.batch_row("b1")
    assert row is not None
    assert row.state == "finished"
    assert row.finished_at is not None


def test_enqueue_records_the_tail(tmp_path: Path) -> None:
    db = open_db(tmp_path / "c.db")
    store = BatchStore(db)
    store.enqueue("b1", BatchRequest(schedule_id=7), T0, "{}")
    store.set_state("b1", "failed", stderr_tail="fetch failed")
    row = store.batch_row("b1")
    assert row is not None
    assert (row.state, row.stderr_tail) == ("failed", "fetch failed")
    db.close()


def test_recover(tmp_path: Path) -> None:
    db = open_db(tmp_path / "c.db")
    store = BatchStore(db)
    store.enqueue("q2", BatchRequest(schedule_id=1), T0 + timedelta(minutes=2), "{}")
    store.enqueue("q1", BatchRequest(schedule_id=1), T0 + timedelta(minutes=1), "{}")
    store.enqueue("r", BatchRequest(schedule_id=1), T0, "{}")
    store.set_state("r", "running")
    recovery = store.recover()
    assert recovery.queued == ["q1", "q2"]
    assert recovery.failed == [("r", 1)]
    row = store.batch_row("r")
    assert row is not None
    assert (row.state, row.reason) == ("failed", "console restarted")


def test_last_finished_and_last_queued(tmp_path: Path) -> None:
    db = open_db(tmp_path / "c.db")
    store = BatchStore(db)
    assert store.last_finished_manifest(1) is None
    assert store.last_queued_at(1) is None
    store.enqueue("done", BatchRequest(schedule_id=1), T0, "{}")
    store.set_state("done", "running")
    start_batch(store, BatchManifest(batch="done", started_at=T0, sim_model="x"))
    store.finish_batch("done", T0)
    store.enqueue("bad", BatchRequest(schedule_id=1), T0 + timedelta(hours=1), "{}")
    store.set_state("bad", "failed", reason="boom", exit_code=2, stderr_tail="tail")
    store.record_skipped("skip", 1, "unchanged", T0 + timedelta(hours=2), manifest="{}")

    manifest = store.last_finished_manifest(1)
    assert manifest is not None
    assert BatchManifest.model_validate_json(manifest).batch == "done"
    assert store.last_finished_manifest(2) is None
    assert store.last_queued_at(1) == T0 + timedelta(hours=2)
    bad = store.batch_row("bad")
    assert bad is not None
    assert (bad.reason, bad.exit_code, bad.stderr_tail) == ("boom", 2, "tail")
    skipped = store.batch_row("skip")
    assert skipped is not None
    assert (skipped.state, skipped.reason) == ("skipped", "unchanged")
    assert [r.batch for r in store.batch_rows(1)] == ["skip", "bad", "done"]
    assert len(store.batch_rows(1, limit=1)) == 1
