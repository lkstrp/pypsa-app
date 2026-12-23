"""Migrations as pure functions on fixed inputs, and `migrate` on a scratch file."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING

import pytest

from console.store.migrations import (
    MIGRATIONS,
    StoreError,
    _statements,
    classify,
    migrate,
    pending,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

_LIST = [(1, "CREATE TABLE a (x)"), (2, "CREATE TABLE b (x)"), (3, "SELECT 1")]


def test_everything_is_pending_before_the_first_migration() -> None:
    assert pending(None, _LIST) == _LIST


def test_only_newer_migrations_are_pending() -> None:
    assert pending(1, _LIST) == _LIST[1:]


def test_nothing_is_pending_at_the_latest_version() -> None:
    assert pending(3, _LIST) == []


def test_a_store_newer_than_the_code_is_refused() -> None:
    with pytest.raises(StoreError, match="newer"):
        pending(4, _LIST)


def test_migrations_are_numbered_from_one_in_order() -> None:
    assert [version for version, _ in MIGRATIONS] == list(range(1, len(MIGRATIONS) + 1))


def test_no_tables_is_an_empty_store() -> None:
    assert classify(set()) == "empty"


def test_a_migrations_table_makes_a_managed_store() -> None:
    assert classify({"schema_migrations", "spans"}) == "managed"


def test_tables_without_a_migrations_table_are_foreign() -> None:
    assert classify({"spans", "batches"}) == "foreign"


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    opened = sqlite3.connect(tmp_path / "x.sqlite")
    yield opened
    opened.close()


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {
        name
        for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }


def test_migrate_initialises_an_empty_file(conn: sqlite3.Connection) -> None:
    migrate(conn)

    assert {"spans", "batches", "schedules", "feedback"} <= _tables(conn)
    versions = [row[0] for row in conn.execute("SELECT version FROM schema_migrations")]
    assert versions == [version for version, _ in MIGRATIONS]
    [(applied_at,)] = conn.execute("SELECT applied_at FROM schema_migrations LIMIT 1")
    assert applied_at


def test_migrate_refuses_a_foreign_file(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    conn.execute("CREATE TABLE spans (span_id TEXT)")
    conn.commit()

    with pytest.raises(StoreError) as excinfo:
        migrate(conn)

    assert str(excinfo.value) == (
        f"{tmp_path / 'x.sqlite'} was not created by this console version: "
        "start it on an empty data dir (CONSOLE_DATA_DIR)"
    )
    assert "schema_migrations" not in _tables(conn)


def test_migrate_refuses_a_newer_version(conn: sqlite3.Connection) -> None:
    migrate(conn)
    conn.execute(
        "INSERT INTO schema_migrations (version, applied_at) VALUES (99, 'later')"
    )
    conn.commit()

    with pytest.raises(StoreError, match="newer"):
        migrate(conn)


def test_migrate_twice_changes_nothing(conn: sqlite3.Connection) -> None:
    migrate(conn)
    first = conn.execute("SELECT * FROM schema_migrations").fetchall()

    migrate(conn)

    assert conn.execute("SELECT * FROM schema_migrations").fetchall() == first


def test_migration_2_adds_feedback_origin_to_a_v1_store(
    conn: sqlite3.Connection,
) -> None:
    import console.store.migrations as m

    v1 = [x for x in MIGRATIONS if x[0] == 1]
    original = m.MIGRATIONS
    m.MIGRATIONS = v1
    try:
        migrate(conn)
    finally:
        m.MIGRATIONS = original
    conn.execute(
        "INSERT INTO feedback (id, received_at, service_name, trusted, kind, comment, "
        "context, diagnostics, images) "
        "VALUES ('a', 't', 's', 1, 'bug', 'c', '{}', '{}', '[]')"
    )
    conn.commit()

    migrate(conn)

    assert conn.execute("SELECT origin FROM feedback").fetchall() == [(None,)]
    assert [r[0] for r in conn.execute("SELECT version FROM schema_migrations")] == [
        v for v, _ in MIGRATIONS
    ]


def test_feedback_status_defaults_to_untriaged_and_rejects_unknown_values(
    conn: sqlite3.Connection,
) -> None:
    migrate(conn)
    conn.execute(
        "INSERT INTO feedback (id, received_at, service_name, trusted, kind, comment, "
        "context, diagnostics, images) VALUES ('f', 't', 's', 1, 'bug', 'c', '{}', "
        "'{}', '[]')"
    )

    assert conn.execute("SELECT status FROM feedback").fetchone() == ("untriaged",)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE feedback SET status = 'bogus'")


def test_the_outcome_model_column_becomes_a_chat_entry_in_the_models_label(
    conn: sqlite3.Connection,
) -> None:
    for version, script in MIGRATIONS[:2]:
        for statement in _statements(script):
            conn.execute(statement)
    conn.execute(
        "CREATE TABLE schema_migrations "
        "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    conn.executemany(
        "INSERT INTO schema_migrations VALUES (?, 'then')",
        [(version,) for version, _ in MIGRATIONS[:2]],
    )
    conn.execute(
        "INSERT INTO outcomes (trial_id, key, assistant_model, report_ids, status, "
        "expectations, turns_used, runs, checks, closure, wall_seconds, tokens, "
        "sim_tokens, judge_tokens, judges) "
        "VALUES ('t1', 'k', 'gpt-old', '[]', 'pass', '[]', 1, '[]', '{}', 'done', "
        "0, '{}', '{}', '{}', '[]')"
    )
    conn.commit()

    migrate(conn)

    assert conn.execute("SELECT assistant_models FROM outcomes").fetchall() == [
        ("chat=gpt-old",)
    ]


def test_a_batch_manifests_model_becomes_a_chat_entry(
    conn: sqlite3.Connection,
) -> None:
    for version, script in MIGRATIONS[:2]:
        for statement in _statements(script):
            conn.execute(statement)
    conn.execute(
        "CREATE TABLE schema_migrations "
        "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    conn.executemany(
        "INSERT INTO schema_migrations VALUES (?, 'then')",
        [(version,) for version, _ in MIGRATIONS[:2]],
    )
    conn.executemany(
        "INSERT INTO batches (batch, manifest, started_at, trigger) "
        "VALUES (?, ?, 'then', 'manual')",
        [
            ("b1", json.dumps({"batch": "b1", "assistant_model": "gpt-old"})),
            ("b2", json.dumps({"batch": "b2", "assistant_model": None})),
        ],
    )
    conn.commit()

    migrate(conn)

    rows = conn.execute("SELECT batch, manifest FROM batches ORDER BY batch")
    manifests = {batch: json.loads(manifest) for batch, manifest in rows}
    assert manifests["b1"] == {"batch": "b1", "assistant_models": {"chat": "gpt-old"}}
    assert "assistant_models" not in manifests["b2"]


_SCHEMA_4_TABLES = {"tool_definitions", "session_records", "labels", "review_samples"}


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }


def test_migrating_an_empty_file_reaches_the_latest_version(
    conn: sqlite3.Connection,
) -> None:
    migrate(conn)

    assert conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone() == (
        len(MIGRATIONS),
    )
    assert _SCHEMA_4_TABLES <= _tables(conn)


def test_a_version_3_file_gains_the_four_tables_and_keeps_its_spans(
    conn: sqlite3.Connection,
) -> None:
    for version, script in MIGRATIONS[:3]:
        for statement in _statements(script):
            conn.execute(statement)
    conn.execute(
        "CREATE TABLE schema_migrations "
        "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    conn.executemany(
        "INSERT INTO schema_migrations VALUES (?, 'then')",
        [(version,) for version, _ in MIGRATIONS[:3]],
    )
    conn.execute(
        "INSERT INTO spans (span_id, trace_id, name, kind, status_code, start_ns, "
        "end_ns, attributes, resource, received_ns) "
        "VALUES ('sp', 't', 'n', 1, 0, 1, 2, '{}', '{}', 3)"
    )
    conn.commit()
    assert not _SCHEMA_4_TABLES & _tables(conn)

    migrate(conn)

    assert _SCHEMA_4_TABLES <= _tables(conn)
    assert conn.execute("SELECT span_id FROM spans").fetchall() == [("sp",)]


def test_migration_5_moves_inline_tool_definitions_to_their_table(
    conn: sqlite3.Connection,
) -> None:
    import console.store.migrations as m

    original = m.MIGRATIONS
    m.MIGRATIONS = [x for x in MIGRATIONS if x[0] <= 4]
    try:
        migrate(conn)
    finally:
        m.MIGRATIONS = original
    definitions = json.dumps([{"name": "add"}])
    conn.execute(
        "INSERT INTO spans (span_id, trace_id, name, kind, status_code, start_ns, "
        "end_ns, attributes, resource, received_ns) "
        "VALUES ('s1', 't1', 'chat', 1, 0, 1, 2, ?, '{}', 3)",
        (json.dumps({"gen_ai.tool.definitions": definitions, "keep": 1}),),
    )
    conn.commit()

    migrate(conn)

    [(raw,)] = conn.execute("SELECT attributes FROM spans").fetchall()
    attributes = json.loads(raw)
    assert "gen_ai.tool.definitions" not in attributes
    assert attributes["keep"] == 1
    digest = attributes["pypsa_console.tool_definitions_hash"]
    assert conn.execute(
        "SELECT definitions FROM tool_definitions WHERE hash = ?", (digest,)
    ).fetchall() == [(definitions,)]


def test_migration_7_marks_weeks_sampled_before_it(conn: sqlite3.Connection) -> None:
    import console.store.migrations as m

    original = m.MIGRATIONS
    m.MIGRATIONS = [x for x in MIGRATIONS if x[0] <= 6]
    try:
        migrate(conn)
    finally:
        m.MIGRATIONS = original
    conn.execute(
        "INSERT INTO review_samples VALUES ('2026-W01', 's1', 'random'), "
        "('2026-W01', 's2', 'signal')"
    )
    conn.commit()

    migrate(conn)

    assert conn.execute("SELECT week FROM review_weeks").fetchall() == [("2026-W01",)]


def test_migration_8_moves_the_request_parameters_tool_lists(
    conn: sqlite3.Connection,
) -> None:
    # Stores past migration 5 kept the copy inside `model_request_parameters`.
    import console.store.migrations as m

    original = m.MIGRATIONS
    m.MIGRATIONS = [x for x in MIGRATIONS if x[0] <= 7]
    try:
        migrate(conn)
    finally:
        m.MIGRATIONS = original
    tools = [{"name": "add"}]
    parameters = {"function_tools": tools, "output_tools": [], "thinking": None}
    conn.execute(
        "INSERT INTO spans (span_id, trace_id, name, kind, status_code, start_ns, "
        "end_ns, attributes, resource, received_ns) "
        "VALUES ('s1', 't1', 'chat', 1, 0, 1, 2, ?, '{}', 3)",
        (json.dumps({"model_request_parameters": json.dumps(parameters)}),),
    )
    conn.commit()

    migrate(conn)

    [(raw,)] = conn.execute("SELECT attributes FROM spans").fetchall()
    stored = json.loads(json.loads(raw)["model_request_parameters"])
    assert stored["output_tools"] == []
    assert stored["thinking"] is None
    digest = stored["function_tools"]["$tool_definitions_hash"]
    assert conn.execute(
        "SELECT definitions FROM tool_definitions WHERE hash = ?", (digest,)
    ).fetchall() == [(json.dumps(tools, separators=(",", ":")),)]


def test_migration_9_drops_seeded_and_keeps_the_rows_other_values(
    conn: sqlite3.Connection,
) -> None:
    import console.store.migrations as m

    original = m.MIGRATIONS
    m.MIGRATIONS = [x for x in MIGRATIONS if x[0] <= 8]
    try:
        migrate(conn)
    finally:
        m.MIGRATIONS = original
    conn.execute(
        "INSERT INTO outcomes (trial_id, key, topic, country, seeded, "
        "assistant_models, report_ids, status, passed, expectations, turns_used, "
        "bundle_produced, runs, charts, checks, closure, wall_seconds, tokens, "
        "sim_tokens, judge_tokens, judges, cost_eur) "
        "VALUES ('t1', 'case', 'wind', 'FR', 1, 'chat=model-a', '[\"r1\"]', "
        "'stalled', 0, '[]', 7, 1, '[\"run\"]', 3, '{}', '{}', 12.5, '{\"in\": 1}', "
        "'{\"in\": 2}', '{\"in\": 3}', '[]', 0.25)"
    )
    conn.commit()
    before = _outcome_row(conn)
    assert before.pop("seeded") == 1

    migrate(conn)

    assert _outcome_row(conn) == before
    with closing(sqlite3.connect(":memory:")) as fresh:
        migrate(fresh)
        table_info = "PRAGMA table_info(outcomes)"
        assert (
            conn.execute(table_info).fetchall() == fresh.execute(table_info).fetchall()
        )


def _outcome_row(conn: sqlite3.Connection) -> dict[str, object]:
    cursor = conn.execute("SELECT * FROM outcomes")
    [row] = cursor.fetchall()
    return dict(zip([c[0] for c in cursor.description], row, strict=True))
