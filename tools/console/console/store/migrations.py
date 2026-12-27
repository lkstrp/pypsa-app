"""Numbered schema migrations for the console's one SQLite file.

Migration 1 is the whole schema. A file with tables but no `schema_migrations`
was not made by this code, and is refused instead of guessed at.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from typing import TYPE_CHECKING, Literal

from console.store.spans import (
    REQUEST_PARAMETERS_ATTR,
    TOOL_DEFINITIONS_ATTR,
    dedupe_tool_definitions,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

_TABLE = "schema_migrations"

_SCHEMA_1 = """
CREATE TABLE spans (
  span_id TEXT PRIMARY KEY, trace_id TEXT NOT NULL, parent_span_id TEXT,
  name TEXT NOT NULL, kind INTEGER NOT NULL, status_code INTEGER NOT NULL,
  status_message TEXT, start_ns INTEGER NOT NULL, end_ns INTEGER NOT NULL,
  attributes TEXT NOT NULL, resource TEXT NOT NULL, scope TEXT,
  session_id TEXT, message_id TEXT, received_ns INTEGER NOT NULL);
CREATE INDEX spans_trace ON spans(trace_id);
CREATE INDEX spans_session ON spans(session_id, start_ns);
CREATE INDEX spans_message ON spans(session_id, message_id);

CREATE TABLE feedback (
  id TEXT PRIMARY KEY, received_at TEXT NOT NULL, service_name TEXT NOT NULL,
  trusted INTEGER NOT NULL,
  kind TEXT NOT NULL CHECK(kind IN ('bug','idea','other')),
  comment TEXT NOT NULL, contact TEXT, context TEXT NOT NULL,
  diagnostics TEXT NOT NULL, session_id TEXT, images TEXT NOT NULL,
  seen INTEGER NOT NULL DEFAULT 0, reporter TEXT,
  status TEXT NOT NULL DEFAULT 'untriaged'
    CHECK(status IN ('untriaged','filed','dismissed')),
  issue INTEGER, note TEXT);
CREATE INDEX feedback_received_at ON feedback (received_at);
CREATE INDEX feedback_session_id ON feedback (session_id);
CREATE INDEX feedback_status ON feedback (status, received_at);

CREATE TABLE schedules (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
  schedule TEXT NOT NULL, kinds TEXT, tier TEXT, only_names TEXT,
  trials INTEGER,
  until TEXT NOT NULL DEFAULT 'bundle', reuse INTEGER NOT NULL DEFAULT 1,
  aa INTEGER NOT NULL DEFAULT 0, token_cap INTEGER, eur_cap REAL,
  enabled INTEGER NOT NULL DEFAULT 0, last_batch TEXT, last_state TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE batches (
  batch TEXT PRIMARY KEY, manifest TEXT NOT NULL,
  started_at TEXT NOT NULL, finished_at TEXT,
  state TEXT NOT NULL DEFAULT 'running', schedule_id INTEGER, reason TEXT,
  exit_code INTEGER, stderr_tail TEXT, aa INTEGER NOT NULL DEFAULT 0,
  queued_at TEXT, cost_eur REAL, cap_eur REAL, budget_exhausted INTEGER,
  cap_tokens_spent INTEGER, cap_eur_spent REAL, commit_drift TEXT,
  kinds TEXT, tier TEXT, only_names TEXT, trials INTEGER NOT NULL DEFAULT 1,
  until TEXT NOT NULL DEFAULT 'bundle', reuse INTEGER NOT NULL DEFAULT 0,
  token_cap INTEGER, eur_cap REAL,
  trigger TEXT NOT NULL CHECK(trigger IN ('schedule','manual')));
CREATE TABLE trials (
  trial_id TEXT PRIMARY KEY, trial_key TEXT, case_name TEXT NOT NULL,
  kind TEXT NOT NULL, tier TEXT NOT NULL, trial_index INTEGER NOT NULL,
  origin_batch TEXT NOT NULL, recorded_at TEXT NOT NULL, branch_path TEXT);
CREATE INDEX trials_key ON trials(trial_key);
CREATE TABLE interviews (
  batch TEXT NOT NULL, name TEXT NOT NULL, session_id TEXT, project_id TEXT,
  trial_id TEXT NOT NULL, reused INTEGER NOT NULL DEFAULT 0, deleted_at TEXT,
  PRIMARY KEY (batch, name));
CREATE INDEX interviews_session ON interviews(session_id);
CREATE TABLE outcomes (
  trial_id TEXT PRIMARY KEY, key TEXT NOT NULL, topic TEXT, country TEXT,
  seeded INTEGER NOT NULL DEFAULT 0, assistant_model TEXT,
  report_ids TEXT NOT NULL, status TEXT NOT NULL, passed INTEGER,
  expectations TEXT NOT NULL, error TEXT, turns_used INTEGER NOT NULL,
  bundle_produced INTEGER NOT NULL DEFAULT 0, runs TEXT NOT NULL,
  run_dispatched INTEGER NOT NULL DEFAULT 0, charts INTEGER NOT NULL DEFAULT 0,
  checks TEXT NOT NULL, closure TEXT NOT NULL,
  post_result_turns INTEGER NOT NULL DEFAULT 0, wall_seconds REAL NOT NULL,
  tokens TEXT NOT NULL, sim_tokens TEXT NOT NULL, assistant_cost TEXT,
  judge_tokens TEXT NOT NULL, metrics TEXT, judges TEXT NOT NULL, cost_parts TEXT,
  cost_eur REAL);
CREATE TABLE branch_trees (
  batch TEXT NOT NULL, case_name TEXT NOT NULL, trial_index INTEGER NOT NULL,
  tree TEXT NOT NULL, PRIMARY KEY (batch, case_name, trial_index));
"""

_SCHEMA_2 = "ALTER TABLE feedback ADD COLUMN origin TEXT;"

# The old single model becomes the `chat` node's entry, in the outcomes' `node=model`
# label and in each batch manifest's `assistant_models` map.
_SCHEMA_3 = """
ALTER TABLE outcomes RENAME COLUMN assistant_model TO assistant_models;
UPDATE outcomes SET assistant_models = 'chat=' || assistant_models
  WHERE assistant_models IS NOT NULL;
UPDATE batches SET manifest = json_set(
    json_remove(manifest, '$.assistant_model'),
    '$.assistant_models',
    json_object('chat', json_extract(manifest, '$.assistant_model')))
  WHERE json_extract(manifest, '$.assistant_model') IS NOT NULL;
"""

_SCHEMA_4 = """
CREATE TABLE tool_definitions (
  hash TEXT PRIMARY KEY, definitions TEXT NOT NULL, first_seen_ns INTEGER NOT NULL);
CREATE TABLE session_records (
  session_id TEXT PRIMARY KEY, record TEXT NOT NULL,
  stale INTEGER NOT NULL DEFAULT 0, computed_ns INTEGER NOT NULL);
CREATE TABLE labels (
  session_id TEXT PRIMARY KEY, outcome TEXT NOT NULL,
  outcome_confirmed INTEGER NOT NULL, failure_modes TEXT NOT NULL,
  note TEXT NOT NULL DEFAULT '', labelled_at TEXT NOT NULL);
CREATE TABLE review_samples (
  week TEXT NOT NULL, session_id TEXT NOT NULL,
  picked_by TEXT NOT NULL CHECK(picked_by IN ('random','signal')),
  PRIMARY KEY (week, session_id));
"""


def _move_inline_tool_definitions(conn: sqlite3.Connection) -> None:
    """Store spans' inline tool definitions once, as ingest does since migration 4.

    Both copies go: `gen_ai.tool.definitions` and the tool lists inside
    `model_request_parameters`. A span already moved is left as it is.
    """
    rows = conn.execute(
        "SELECT span_id, attributes, received_ns FROM spans "
        "WHERE json_type(attributes, ?) IS NOT NULL "
        "OR json_type(attributes, ?) IS NOT NULL",
        (f'$."{TOOL_DEFINITIONS_ATTR}"', f'$."{REQUEST_PARAMETERS_ATTR}"'),
    ).fetchall()
    for span_id, raw, received_ns in rows:
        before = json.loads(raw)
        attributes = dedupe_tool_definitions(conn, before, received_ns)
        if attributes == before:
            continue
        conn.execute(
            "UPDATE spans SET attributes = ? WHERE span_id = ?",
            (json.dumps(attributes), span_id),
        )


# `session_models` reads the requested models off this index instead of
# parsing every span's attributes on each settings read. `session_id` in the key
# lets the scan skip the table rows.
_SCHEMA_6 = """
CREATE INDEX spans_session_model
  ON spans(json_extract(attributes, '$."gen_ai.request.model"'), session_id)
  WHERE session_id IS NOT NULL;
"""


# A week with nothing to pick has no `review_samples` rows, so this table marks
# a week as sampled; weeks sampled before it count as fixed.
_SCHEMA_7 = """
CREATE TABLE review_weeks (week TEXT PRIMARY KEY);
INSERT INTO review_weeks (week) SELECT DISTINCT week FROM review_samples;
"""

# Dropped without a backfill, as nothing reads the value.
_SCHEMA_9 = "ALTER TABLE outcomes DROP COLUMN seeded;"

# Node spans outside any turn, stored before ingest attributed them.
_SCHEMA_10 = """
UPDATE spans SET session_id = json_extract(attributes, '$."pypsa_app.session_id"')
WHERE session_id IS NULL AND parent_span_id IS NULL AND name GLOB 'node:*';
"""

_SCHEMA_11 = """
CREATE TABLE graph_definitions (
  hash TEXT PRIMARY KEY, definition TEXT NOT NULL,
  first_seen_ns INTEGER NOT NULL, last_seen_ns INTEGER NOT NULL
);
"""


# A step is a SQL script or, for a data backfill, a function of the connection.
type Migration = tuple[int, str | Callable[[sqlite3.Connection], None]]

MIGRATIONS: list[Migration] = [
    (1, _SCHEMA_1),
    (2, _SCHEMA_2),
    (3, _SCHEMA_3),
    (4, _SCHEMA_4),
    (5, _move_inline_tool_definitions),
    (6, _SCHEMA_6),
    (7, _SCHEMA_7),
    # Migration 5 again, for stores it reached before it moved the request's copy.
    (8, _move_inline_tool_definitions),
    (9, _SCHEMA_9),
    (10, _SCHEMA_10),
    (11, _SCHEMA_11),
]


class StoreError(Exception):
    """The store file cannot be used by this console version."""


def pending(current: int | None, migrations: Sequence[Migration]) -> list[Migration]:
    """Return the migrations newer than `current` (None: none applied), in order."""
    latest = max((version for version, _ in migrations), default=0)
    if current is not None and current > latest:
        msg = (
            f"the store is at schema version {current}, newer than this code ({latest})"
        )
        raise StoreError(msg)
    return [m for m in sorted(migrations) if m[0] > (current or 0)]


def classify(table_names: set[str]) -> Literal["empty", "managed", "foreign"]:
    """Whether a file has no tables, a migration record, or tables of unknown origin."""
    if not table_names:
        return "empty"
    return "managed" if _TABLE in table_names else "foreign"


def _statements(script: str) -> list[str]:
    """Split `script` into complete statements, so they run inside one transaction."""
    found: list[str] = []
    buffer = ""
    for line in script.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            found.append(buffer.strip())
            buffer = ""
    return found


def _path(conn: sqlite3.Connection) -> str:
    row = conn.execute("PRAGMA database_list").fetchone()
    return str(row[2]) or ":memory:"


def migrate(conn: sqlite3.Connection) -> None:
    """Apply the pending migrations, each recorded in `schema_migrations`.

    Runs in one write transaction, so two processes opening a new file at once
    take turns and the second finds nothing left to do.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        names = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        kind = classify(names)
        if kind == "foreign":
            msg = (
                f"{_path(conn)} was not created by this console version: "
                "start it on an empty data dir (CONSOLE_DATA_DIR)"
            )
            raise StoreError(msg)  # noqa: TRY301 - rolled back just below
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations "
            "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        [(current,)] = conn.execute(
            "SELECT MAX(version) FROM schema_migrations"
        ).fetchall()
        for version, step in pending(current, MIGRATIONS):
            if callable(step):
                step(conn)
            else:
                for statement in _statements(step):
                    conn.execute(statement)
            conn.execute(
                "INSERT INTO schema_migrations (version, applied_at) "
                "VALUES (?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))",
                (version,),
            )
    except BaseException:
        conn.rollback()
        raise
    conn.commit()
