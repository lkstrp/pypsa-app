"""The triggers and settings store, and the batch state columns."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError

from console.batches import BatchStore
from console.evals.pricing import ModelPrice
from console.evals.report import BatchManifest
from console.triggers import Settings, TriggerIn, TriggerStore

if TYPE_CHECKING:
    from pathlib import Path

T0 = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)

_OLD_SCHEMA = """
CREATE TABLE batches (batch TEXT PRIMARY KEY, manifest TEXT NOT NULL,
  started_at TEXT NOT NULL, finished_at TEXT);
CREATE TABLE interviews (batch TEXT NOT NULL, name TEXT NOT NULL,
  session_id TEXT, project_id TEXT, trial_id TEXT NOT NULL,
  reused INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (batch, name));
CREATE TABLE outcomes (trial_id TEXT PRIMARY KEY, status TEXT NOT NULL,
  passed INTEGER, expectations TEXT NOT NULL, metrics TEXT, judges TEXT NOT NULL,
  tokens TEXT NOT NULL, sim_tokens TEXT NOT NULL, cost_eur REAL);
"""

_OLD_TRIGGERS = """
CREATE TABLE triggers (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
  kind TEXT NOT NULL CHECK(kind IN ('schedule','pr')),
  schedule TEXT, kinds TEXT, tier TEXT, only_names TEXT, trials INTEGER,
  until TEXT NOT NULL DEFAULT 'bundle', reuse INTEGER NOT NULL DEFAULT 1,
  aa INTEGER NOT NULL DEFAULT 0, token_cap INTEGER, eur_cap REAL,
  enabled INTEGER NOT NULL DEFAULT 0, last_batch TEXT, last_state TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
"""


def _new(**overrides: object) -> TriggerIn:
    data: dict[str, object] = {"name": "t", "kind": "schedule", "schedule": "0 2 * * *"}
    data.update(overrides)
    return TriggerIn.model_validate(data)


def test_old_store_is_migrated_and_keeps_rows(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(_OLD_SCHEMA)
    manifest = BatchManifest(batch="old", started_at=T0)
    conn.execute(
        "INSERT INTO batches VALUES (?, ?, ?, NULL)",
        ("old", manifest.model_dump_json(), "2026-01-10T12:00:00.000000Z"),
    )
    done = BatchManifest(batch="done", started_at=T0)
    conn.execute(
        "INSERT INTO batches VALUES (?, ?, ?, ?)",
        (
            "done",
            done.model_dump_json(),
            "2026-01-09T12:00:00.000000Z",
            "2026-01-09T13:00:00.000000Z",
        ),
    )
    conn.commit()
    conn.close()

    store = BatchStore(path)
    assert store.recover().queued == []
    rows = {r.batch: r for r in store.batch_rows()}
    assert rows["done"].state == "finished"
    row = rows["old"]
    assert row.state == "running"
    assert row.trigger_id is None
    assert row.manifest == manifest
    store.close()
    BatchStore(path).close()  # a second open migrates nothing and does not fail


def test_trigger_crud(tmp_path: Path) -> None:
    store = TriggerStore(tmp_path / "c.db")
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
        _new(kind="bogus")
    with pytest.raises(ValidationError):
        _new(token_cap=0)


def test_old_triggers_table_still_loads_and_drops_pr_rows(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(_OLD_TRIGGERS)
    conn.execute(
        "INSERT INTO triggers (name, kind, schedule, created_at, updated_at) "
        "VALUES ('old', 'schedule', '0 2 * * *', 'a', 'a')"
    )
    conn.execute(
        "INSERT INTO triggers (id, name, kind, created_at, updated_at) "
        "VALUES (99, 'old pr', 'pr', 'a', 'a')"
    )
    conn.commit()
    conn.close()

    store = TriggerStore(path)
    [old] = store.list()
    assert old.name == "old"
    store.create(_new(name="n"))
    assert [t.name for t in store.list()] == ["old", "n"]
    store.close()


def test_leftover_pr_rows_are_dropped_on_open(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(_OLD_TRIGGERS)
    conn.execute(
        "INSERT INTO triggers (id, name, kind, created_at, updated_at) "
        "VALUES (99, 'old pr', 'pr', 'a', 'a')"
    )
    conn.commit()
    conn.close()

    store = TriggerStore(path)
    assert store.get(99) is None
    assert store.update(99, _new(name="taken")) is None
    assert store.delete(99) is False
    assert store.create(_new(name="old pr")).name == "old pr"
    store.close()


def test_dropped_pr_rows_leave_no_batches_to_a_reused_id(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(_OLD_TRIGGERS)
    conn.execute(
        "INSERT INTO triggers (id, name, kind, created_at, updated_at) "
        "VALUES (1, 'old pr', 'pr', 'a', 'a')"
    )
    conn.commit()
    conn.close()
    batches = BatchStore(path)
    batches.enqueue("pr-batch", 1, False, T0)  # noqa: FBT003
    batches.close()

    store = TriggerStore(path)
    made = store.create(_new(name="n"))
    store.close()
    batches = BatchStore(path)
    assert made.id == 1
    assert batches.batch_rows(trigger_id=made.id) == []
    batches.close()


def test_seed_defaults_once(tmp_path: Path) -> None:
    store = TriggerStore(tmp_path / "c.db")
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
    for trigger in store.list():
        store.delete(trigger.id)
    assert store.seed_defaults() is False
    assert store.list() == []


MODELS = ("sim-m", "judge-m")


def _rate(value: float) -> ModelPrice:
    return ModelPrice(input=value, output=2, cache_read=0.1, cache_write=1.5)


def test_settings_round_trip(tmp_path: Path) -> None:
    store = TriggerStore(tmp_path / "c.db")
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
    store = TriggerStore(tmp_path / "c.db")
    old = Settings(prices={"sim-m": _rate(1), "old-m": _rate(9), "other": _rate(8)})
    store.put_settings(old, ("sim-m", "old-m", "other"))
    assert store.settings(MODELS).prices == {"sim-m": _rate(1), "judge-m": None}
    store.put_settings(store.settings(MODELS), MODELS)
    assert set(store.settings(("old-m", "other")).prices.values()) == {None}


def test_enqueue_then_start_keeps_state_and_trigger(tmp_path: Path) -> None:
    store = BatchStore(tmp_path / "c.db")
    store.enqueue("b1", 7, aa=True, at=T0)
    [row] = store.batch_rows()
    assert (row.state, row.trigger_id, row.aa) == ("queued", 7, True)
    assert row.queued_at == T0

    store.set_state("b1", "running")
    store.start_batch(BatchManifest(batch="b1", started_at=T0, aa=True))
    row = store.batch_row("b1")
    assert row is not None
    assert (row.state, row.trigger_id, row.aa) == ("running", 7, True)
    assert row.manifest is not None
    assert row.manifest.aa is True

    store.finish_batch("b1", T0 + timedelta(hours=1))
    row = store.batch_row("b1")
    assert row is not None
    assert row.state == "finished"
    assert row.finished_at is not None


def test_enqueue_records_the_tail(tmp_path: Path) -> None:
    store = BatchStore(tmp_path / "c.db")
    store.enqueue("b1", 7, aa=False, at=T0)
    store.set_state("b1", "failed", stderr_tail="fetch failed")
    row = store.batch_row("b1")
    assert row is not None
    assert (row.state, row.stderr_tail) == ("failed", "fetch failed")
    store.close()


def test_recover(tmp_path: Path) -> None:
    store = BatchStore(tmp_path / "c.db")
    store.enqueue("q2", 1, aa=False, at=T0 + timedelta(minutes=2))
    store.enqueue("q1", 1, aa=False, at=T0 + timedelta(minutes=1))
    store.enqueue("r", 1, aa=False, at=T0)
    store.set_state("r", "running")
    recovery = store.recover()
    assert recovery.queued == ["q1", "q2"]
    assert recovery.failed == [("r", 1)]
    row = store.batch_row("r")
    assert row is not None
    assert (row.state, row.reason) == ("failed", "console restarted")


def test_recover_leaves_cli_batches(tmp_path: Path) -> None:
    store = BatchStore(tmp_path / "c.db")
    store.start_batch(BatchManifest(batch="cli", started_at=T0))
    assert store.recover().queued == []
    row = store.batch_row("cli")
    assert row is not None
    assert row.state == "running"


def test_last_finished_and_last_queued(tmp_path: Path) -> None:
    store = BatchStore(tmp_path / "c.db")
    assert store.last_finished_manifest(1) is None
    assert store.last_queued_at(1) is None
    store.enqueue("done", 1, aa=False, at=T0)
    store.set_state("done", "running")
    store.start_batch(BatchManifest(batch="done", started_at=T0, sim_model="x"))
    store.finish_batch("done", T0)
    store.enqueue("bad", 1, aa=False, at=T0 + timedelta(hours=1))
    store.set_state("bad", "failed", reason="boom", exit_code=2, stderr_tail="tail")
    store.record_skipped("skip", 1, "unchanged", T0 + timedelta(hours=2))

    manifest = store.last_finished_manifest(1)
    assert manifest is not None
    assert manifest.batch == "done"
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
