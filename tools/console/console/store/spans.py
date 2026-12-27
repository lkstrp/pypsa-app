"""SQLite span store: one file, one `spans` table, ids denormalized per trace.

The app opens exactly one `turn` span per trace, so trace id and turn are the
same thing: a trace's other spans carry no session/message id of their own
and get them copied from that trace's `turn` row, either immediately (the
`turn` row already exists) or once it arrives (a later `ingest` backfills
every row still unattributed for that trace).

A root span other than `turn` that names its session takes that id and no
message id.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import sqlite3

    from console.store.db import Database


@dataclass(frozen=True, slots=True)
class SpanRecord:
    """One flattened OTLP span, as it moves through `SpanStore`.

    `session_id`/`message_id` are `None` fresh off the wire; the store fills
    them in at ingest (or read-back) time. `message_id` stays `None` on a span
    outside any turn.
    """

    span_id: str
    trace_id: str
    parent_span_id: str | None
    name: str
    kind: int
    status_code: int
    status_message: str | None
    start_ns: int
    end_ns: int
    attributes: dict[str, Any]
    resource: dict[str, Any]
    scope: str | None
    session_id: str | None
    message_id: str | None


TURN_SPAN_NAME = "turn"
ATTR_GRAPH_HASH = "pypsa_app.graph_hash"
ATTR_SESSION_ID = "pypsa_app.session_id"
ATTR_MESSAGE_ID = "pypsa_app.message_id"
TOOL_DEFINITIONS_ATTR = "gen_ai.tool.definitions"
TOOL_DEFINITIONS_HASH_ATTR = "pypsa_console.tool_definitions_hash"
REQUEST_PARAMETERS_ATTR = "model_request_parameters"
_REQUEST_TOOL_KEYS = ("function_tools", "output_tools")
_HASH_REF = "$tool_definitions_hash"
_MODEL_ATTR = "gen_ai.request.model"
# Matches the `spans_session_model` expression index (migration 6) word for word,
# so the planner reads the models off the index without parsing any span's JSON.
SESSION_MODELS_SQL = (
    "SELECT DISTINCT json_extract(attributes, '$.\"gen_ai.request.model\"') AS model "
    "FROM spans WHERE session_id IS NOT NULL"
)

_COLUMNS = (
    "span_id, trace_id, parent_span_id, name, kind, status_code, status_message, "
    "start_ns, end_ns, attributes, resource, scope, session_id, message_id, received_ns"
)
# Every query below interpolates only `_COLUMNS`, this module's own static
# column list, never caller-supplied data - not the sqlite string-building
# footgun S608 is watching for.
_INSERT_SQL = (
    f"INSERT OR IGNORE INTO spans ({_COLUMNS}) "  # noqa: S608
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?)"
)
_SELECT_BY_TRACE_SQL = (
    f"SELECT {_COLUMNS} FROM spans WHERE trace_id = ? ORDER BY start_ns"  # noqa: S608
)
_SELECT_BY_MESSAGE_SQL = (
    f"SELECT {_COLUMNS} FROM spans "  # noqa: S608
    "WHERE session_id = ? AND message_id = ? ORDER BY start_ns"
)
_SELECT_BY_SPAN_SQL = f"SELECT {_COLUMNS} FROM spans WHERE span_id = ?"  # noqa: S608
_SELECT_TURNS_SQL = f"SELECT {_COLUMNS} FROM spans WHERE name = ? ORDER BY start_ns"  # noqa: S608
_SELECT_TURNS_FOR_SESSION_SQL = (
    f"SELECT {_COLUMNS} FROM spans "  # noqa: S608
    "WHERE name = ? AND session_id = ? ORDER BY start_ns"
)

_SOURCE_SQL = "COALESCE(json_extract(resource, '$.\"service.name\"'), 'unknown')"
_SELECT_NEWEST_TURN_BY_SOURCE_SQL = (
    f"SELECT {_COLUMNS}, source FROM ("  # noqa: S608
    f"SELECT *, {_SOURCE_SQL} AS source, ROW_NUMBER() OVER ("
    f"PARTITION BY {_SOURCE_SQL} ORDER BY start_ns DESC, span_id DESC) AS rank "
    "FROM spans WHERE name = 'turn') WHERE rank = 1"
)


def _row_to_record(row: sqlite3.Row) -> SpanRecord:
    return SpanRecord(
        span_id=row["span_id"],
        trace_id=row["trace_id"],
        parent_span_id=row["parent_span_id"],
        name=row["name"],
        kind=row["kind"],
        status_code=row["status_code"],
        status_message=row["status_message"],
        start_ns=row["start_ns"],
        end_ns=row["end_ns"],
        attributes=json.loads(row["attributes"]),
        resource=json.loads(row["resource"]),
        scope=row["scope"],
        session_id=row["session_id"],
        message_id=row["message_id"],
    )


def _store_definitions(conn: sqlite3.Connection, text: str, now_ns: int) -> str:
    digest = hashlib.sha256(text.encode()).hexdigest()
    conn.execute(
        "INSERT OR IGNORE INTO tool_definitions (hash, definitions, first_seen_ns) "
        "VALUES (?, ?, ?)",
        (digest, text, now_ns),
    )
    return digest


def _request_parameters(attributes: dict[str, Any]) -> dict[str, Any] | None:
    """Return `model_request_parameters` as a dict, None when absent or not one."""
    value = attributes.get(REQUEST_PARAMETERS_ATTR)
    if not isinstance(value, str):
        return None
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def dedupe_tool_definitions(
    conn: sqlite3.Connection, attributes: dict[str, Any], now_ns: int
) -> dict[str, Any]:
    """Swap each copy of the tool set for its sha256 hash, storing it once.

    pydantic-ai sends the set as `gen_ai.tool.definitions` and again as the
    tool lists inside `model_request_parameters`; each list keeps its place there
    as a `{"$tool_definitions_hash": ...}` reference.
    """
    rest = dict(attributes)
    if TOOL_DEFINITIONS_ATTR in rest:
        value = rest.pop(TOOL_DEFINITIONS_ATTR)
        text = value if isinstance(value, str) else json.dumps(value)
        rest[TOOL_DEFINITIONS_HASH_ATTR] = _store_definitions(conn, text, now_ns)
    parameters = _request_parameters(rest)
    if parameters is None:
        return rest
    changed = False
    for key in _REQUEST_TOOL_KEYS:
        tools = parameters.get(key)
        if isinstance(tools, list) and tools:
            text = json.dumps(tools, separators=(",", ":"))
            parameters[key] = {_HASH_REF: _store_definitions(conn, text, now_ns)}
            changed = True
    if changed:
        rest[REQUEST_PARAMETERS_ATTR] = json.dumps(parameters, separators=(",", ":"))
    return rest


class SpanStore:
    """One row per span in the shared database."""

    def __init__(self, db: Database) -> None:
        self._lock = db.lock
        self._conn = db.conn

    def ping(self) -> None:
        """Run `SELECT 1`; raises `sqlite3.Error` when the store is unusable."""
        with self._lock:
            self._conn.execute("SELECT 1").fetchone()

    def ingest(self, spans: list[SpanRecord]) -> list[SpanRecord]:
        """Insert `spans`, denormalize session/message ids, return attributed rows.

        One transaction: every span is inserted (`INSERT OR IGNORE` on
        `span_id`, so a re-posted span is a no-op); each newly inserted `turn`
        row then backfills every unattributed row of its trace (itself
        included), and every other newly inserted row copies its trace's
        `turn` row's ids when one is already known. Returns every row whose
        `session_id` went from unset to set by this call - fresh rows
        attributed immediately, plus older rows backfilled once their trace's
        `turn` arrived - with ids filled in.
        """
        with self._lock:
            conn = self._conn
            try:
                new_span_ids = self._insert_spans(conn, spans)
                attributed_ids = self._attribute_turns(conn, spans, new_span_ids)
                attributed_ids |= self._attribute_children(conn, spans, new_span_ids)
                conn.commit()
            except Exception:
                conn.rollback()
                raise

            if not attributed_ids:
                return []
            # `placeholders` is a fixed run of `?` marks (one per id), the
            # values themselves stay bound as query parameters below.
            placeholders = ",".join("?" for _ in attributed_ids)
            select_sql = (
                f"SELECT {_COLUMNS} FROM spans "  # noqa: S608
                f"WHERE span_id IN ({placeholders}) ORDER BY start_ns"
            )
            rows = conn.execute(select_sql, tuple(attributed_ids)).fetchall()
            return [_row_to_record(row) for row in rows]

    @staticmethod
    def _insert_spans(conn: sqlite3.Connection, spans: list[SpanRecord]) -> set[str]:
        """Insert every span, `INSERT OR IGNORE` on `span_id`; return the new ids."""
        new_span_ids: set[str] = set()
        received_ns = time.time_ns()
        for span in spans:
            attributes = dedupe_tool_definitions(conn, span.attributes, received_ns)
            cursor = conn.execute(
                _INSERT_SQL,
                (
                    span.span_id,
                    span.trace_id,
                    span.parent_span_id,
                    span.name,
                    span.kind,
                    span.status_code,
                    span.status_message,
                    span.start_ns,
                    span.end_ns,
                    json.dumps(attributes),
                    json.dumps(span.resource),
                    span.scope,
                    received_ns,
                ),
            )
            if cursor.rowcount:
                new_span_ids.add(span.span_id)
        return new_span_ids

    @staticmethod
    def _attribute_turns(
        conn: sqlite3.Connection, spans: list[SpanRecord], new_span_ids: set[str]
    ) -> set[str]:
        """For each newly inserted `turn` row, backfill its whole trace."""
        attributed: set[str] = set()
        for span in spans:
            if span.span_id not in new_span_ids or span.name != TURN_SPAN_NAME:
                continue
            session_id = span.attributes.get(ATTR_SESSION_ID)
            message_id = span.attributes.get(ATTR_MESSAGE_ID)
            if session_id is None or message_id is None:
                continue
            rows = conn.execute(
                "UPDATE spans SET session_id = ?, message_id = ? "
                "WHERE trace_id = ? AND session_id IS NULL RETURNING span_id",
                (session_id, message_id, span.trace_id),
            ).fetchall()
            attributed.update(row["span_id"] for row in rows)
        return attributed

    @staticmethod
    def _attribute_children(
        conn: sqlite3.Connection, spans: list[SpanRecord], new_span_ids: set[str]
    ) -> set[str]:
        """For each other newly inserted row, set its ids."""
        attributed: set[str] = set()
        for span in spans:
            if span.span_id not in new_span_ids or span.name == TURN_SPAN_NAME:
                continue
            session_id = span.attributes.get(ATTR_SESSION_ID)
            message_id = None
            if span.parent_span_id is not None or session_id is None:
                turn_row = conn.execute(
                    "SELECT session_id, message_id FROM spans "
                    "WHERE trace_id = ? AND name = ? AND session_id IS NOT NULL",
                    (span.trace_id, TURN_SPAN_NAME),
                ).fetchone()
                if turn_row is None:
                    continue
                session_id, message_id = turn_row
            rows = conn.execute(
                "UPDATE spans SET session_id = ?, message_id = ? "
                "WHERE span_id = ? AND session_id IS NULL RETURNING span_id",
                (session_id, message_id, span.span_id),
            ).fetchall()
            attributed.update(row["span_id"] for row in rows)
        return attributed

    def spans_for_trace(self, trace_id: str) -> list[SpanRecord]:
        with self._lock:
            rows = self._conn.execute(_SELECT_BY_TRACE_SQL, (trace_id,)).fetchall()
        return [_row_to_record(row) for row in rows]

    def spans_for_message(self, session_id: str, message_id: str) -> list[SpanRecord]:
        with self._lock:
            rows = self._conn.execute(
                _SELECT_BY_MESSAGE_SQL, (session_id, message_id)
            ).fetchall()
        return [_row_to_record(row) for row in rows]

    def spans_for_session(self, session_id: str) -> list[SpanRecord]:
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_COLUMNS} FROM spans "  # noqa: S608
                "WHERE session_id = ? ORDER BY start_ns",
                (session_id,),
            ).fetchall()
        return [_row_to_record(row) for row in rows]

    def session_signature(self, session_id: str) -> tuple[int, int]:
        """Return the session's span count and latest end, to spot a change."""
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*), COALESCE(MAX(end_ns), 0) FROM spans "
                "WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        return (row[0], row[1])

    def tool_definitions(self, hash: str) -> list[dict[str, Any]] | None:  # noqa: A002
        with self._lock:
            row = self._conn.execute(
                "SELECT definitions FROM tool_definitions WHERE hash = ?", (hash,)
            ).fetchone()
        return None if row is None else json.loads(row["definitions"])

    def with_tool_definitions(self, span: SpanRecord) -> SpanRecord:
        """`span` with each tool definitions hash swapped back for the definitions."""
        attributes = dict(span.attributes)
        changed = False
        digest = attributes.pop(TOOL_DEFINITIONS_HASH_ATTR, None)
        if digest is not None:
            attributes[TOOL_DEFINITIONS_ATTR] = self._stored_definitions(digest)
            changed = True
        parameters = _request_parameters(attributes)
        if parameters is not None:
            refs = {
                key: ref[_HASH_REF]
                for key in _REQUEST_TOOL_KEYS
                if isinstance(ref := parameters.get(key), dict) and _HASH_REF in ref
            }
            for key, ref in refs.items():
                parameters[key] = self._stored_definitions(ref)
            if refs:
                attributes[REQUEST_PARAMETERS_ATTR] = json.dumps(
                    parameters, separators=(",", ":")
                )
                changed = True
        return replace(span, attributes=attributes) if changed else span

    def _stored_definitions(self, digest: str) -> list[dict[str, Any]]:
        definitions = self.tool_definitions(digest)
        if definitions is None:
            msg = f"no tool definitions stored for hash {digest}"
            raise LookupError(msg)
        return definitions

    def span(self, span_id: str) -> SpanRecord | None:
        with self._lock:
            row = self._conn.execute(_SELECT_BY_SPAN_SQL, (span_id,)).fetchone()
        return None if row is None else _row_to_record(row)

    def turn_spans(self, session_id: str | None = None) -> list[SpanRecord]:
        """Every `turn` row, ordered by start time, optionally scoped to one session."""
        with self._lock:
            if session_id is None:
                rows = self._conn.execute(
                    _SELECT_TURNS_SQL, (TURN_SPAN_NAME,)
                ).fetchall()
            else:
                rows = self._conn.execute(
                    _SELECT_TURNS_FOR_SESSION_SQL, (TURN_SPAN_NAME, session_id)
                ).fetchall()
        return [_row_to_record(row) for row in rows]

    def session_ids(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT session_id FROM spans WHERE session_id IS NOT NULL"
            ).fetchall()
        return [row["session_id"] for row in rows]

    def session_models(self) -> tuple[str, ...]:
        """Every model a stored session's spans request, sorted."""
        with self._lock:
            rows = self._conn.execute(SESSION_MODELS_SQL).fetchall()
        return tuple(sorted(row["model"] for row in rows if row["model"]))

    def has_session(self, session_id: str) -> bool:
        """Return True when any span of `session_id` is stored."""
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM spans WHERE session_id = ? LIMIT 1", (session_id,)
            ).fetchone()
        return row is not None

    def sessions_with_spans(self, session_ids: list[str]) -> set[str]:
        """Return the ids among `session_ids` that have any stored span."""
        if not session_ids:
            return set()
        # One JSON parameter, since a placeholder per id hits SQLite's variable cap.
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT session_id FROM spans "
                "WHERE session_id IN (SELECT value FROM json_each(?))",
                (json.dumps(session_ids),),
            ).fetchall()
        return {row["session_id"] for row in rows}

    def last_span_by_source(self) -> dict[str, int]:
        """Each source's (`service.name`) newest `received_ns`."""
        with self._lock:
            raws = self._conn.execute(
                "SELECT COALESCE(json_extract(resource, '$.\"service.name\"'), "
                "'unknown') AS source, MAX(received_ns) AS last "
                "FROM spans GROUP BY source"
            ).fetchall()
        return {raw["source"]: raw["last"] for raw in raws}

    def newest_turn_by_source(self) -> dict[str, SpanRecord]:
        """Each source's (`service.name`) newest `turn` span."""
        with self._lock:
            rows = self._conn.execute(_SELECT_NEWEST_TURN_BY_SOURCE_SQL).fetchall()
        return {row["source"]: _row_to_record(row) for row in rows}

    def delete_older_than(self, cutoff_ns: int) -> list[str]:
        """Delete spans with `end_ns < cutoff_ns`; return the sessions they were in."""
        with self._lock:
            rows = self._conn.execute(
                "DELETE FROM spans WHERE end_ns < ? RETURNING session_id", (cutoff_ns,)
            ).fetchall()
            self._conn.commit()
        return sorted({row["session_id"] for row in rows if row["session_id"]})
