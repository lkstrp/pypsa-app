"""SQLite store for derived session records, review labels and weekly samples."""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING

from pydantic import BaseModel

if TYPE_CHECKING:
    from collections.abc import Iterable

    from console.store.db import Database


class Label(BaseModel):
    """A reviewer's verdict on one session."""

    outcome: str
    outcome_confirmed: bool
    failure_modes: list[str]
    note: str
    labelled_at: str


class SessionStore:
    """Records, labels and review samples in the shared database."""

    def __init__(self, db: Database) -> None:
        self._lock = db.lock
        self._conn = db.conn

    def put_record(self, session_id: str, record_json: str) -> None:
        """Store (or replace) a session's record and clear its stale flag."""
        with self._lock:
            self._conn.execute(
                "INSERT INTO session_records (session_id, record, stale, computed_ns) "
                "VALUES (?, ?, 0, ?) "
                "ON CONFLICT(session_id) DO UPDATE SET record = excluded.record, "
                "stale = 0, computed_ns = excluded.computed_ns",
                (session_id, record_json, time.time_ns()),
            )
            self._conn.commit()

    def record(self, session_id: str) -> tuple[str, bool] | None:
        """Return the record JSON and its stale flag, or `None` without a record."""
        with self._lock:
            row = self._conn.execute(
                "SELECT record, stale FROM session_records WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        return None if row is None else (row["record"], bool(row["stale"]))

    def mark_stale(self, session_ids: Iterable[str]) -> None:
        """Flag the records of `session_ids`, skipping sessions without one."""
        ids = [(session_id,) for session_id in set(session_ids)]
        if not ids:
            return
        with self._lock:
            self._conn.executemany(
                "UPDATE session_records SET stale = 1 WHERE session_id = ?", ids
            )
            self._conn.commit()

    def mark_all_stale(self) -> None:
        """Flag every stored record."""
        with self._lock:
            self._conn.execute("UPDATE session_records SET stale = 1")
            self._conn.commit()

    def delete_record(self, session_id: str) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM session_records WHERE session_id = ?", (session_id,)
            )
            self._conn.commit()

    def put_label(self, session_id: str, label: Label) -> Label:
        """Store `label` for the session, replacing any earlier one."""
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO labels (session_id, outcome, "
                "outcome_confirmed, failure_modes, note, labelled_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    session_id,
                    label.outcome,
                    int(label.outcome_confirmed),
                    json.dumps(label.failure_modes),
                    label.note,
                    label.labelled_at,
                ),
            )
            self._conn.commit()
        return label

    def label(self, session_id: str) -> Label | None:
        return self.labels([session_id]).get(session_id)

    def labels(self, session_ids: Iterable[str]) -> dict[str, Label]:
        """Return the labels that exist among `session_ids`, keyed by session."""
        wanted = set(session_ids)
        if not wanted:
            return {}
        with self._lock:
            rows = self._conn.execute(
                "SELECT session_id, outcome, outcome_confirmed, failure_modes, "
                "note, labelled_at FROM labels"
            ).fetchall()
        return {
            r["session_id"]: Label(
                outcome=r["outcome"],
                outcome_confirmed=bool(r["outcome_confirmed"]),
                failure_modes=json.loads(r["failure_modes"]),
                note=r["note"],
                labelled_at=r["labelled_at"],
            )
            for r in rows
            if r["session_id"] in wanted
        }

    def failure_modes(self) -> list[str]:
        """Return the distinct failure modes across all labels, sorted."""
        with self._lock:
            rows = self._conn.execute("SELECT failure_modes FROM labels").fetchall()
        return sorted({mode for r in rows for mode in json.loads(r["failure_modes"])})

    def sample(self, week: str) -> list[tuple[str, str]]:
        """Return the week's `(session_id, picked_by)` picks, in session order."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT session_id, picked_by FROM review_samples "
                "WHERE week = ? ORDER BY session_id",
                (week,),
            ).fetchall()
        return [(r["session_id"], r["picked_by"]) for r in rows]

    def has_sample(self, week: str) -> bool:
        """Return True once the week's sample is fixed, even an empty one."""
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM review_weeks WHERE week = ?", (week,)
            ).fetchone()
        return row is not None

    def put_sample(self, week: str, picks: list[tuple[str, str]]) -> None:
        """Fix the week's picks, keeping an existing sample for that week."""
        with self._lock:
            fixed = self._conn.execute(
                "INSERT OR IGNORE INTO review_weeks (week) VALUES (?)", (week,)
            ).rowcount
            if not fixed:
                return
            self._conn.executemany(
                "INSERT OR IGNORE INTO review_samples (week, session_id, picked_by) "
                "VALUES (?, ?, ?)",
                [(week, session_id, by) for session_id, by in picks],
            )
            self._conn.commit()
