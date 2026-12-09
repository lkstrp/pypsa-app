"""The console's feedback inbox: reports and screenshots, never swept with spans."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import suppress
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from testbench.schemas import (
    FeedbackContext,
    FeedbackDetail,
    FeedbackDiagnostics,
    FeedbackIn,
    FeedbackRow,
)

if TYPE_CHECKING:
    from pathlib import Path

_MEMORY_PATH = ":memory:"
_EXTENSIONS = {"image/png": "png", "image/jpeg": "jpg"}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS feedback (
  id TEXT PRIMARY KEY, received_at TEXT NOT NULL, service_name TEXT NOT NULL,
  trusted INTEGER NOT NULL,
  kind TEXT NOT NULL CHECK(kind IN ('bug','idea','other')),
  comment TEXT NOT NULL, contact TEXT, context TEXT NOT NULL,
  diagnostics TEXT NOT NULL, session_id TEXT, images TEXT NOT NULL,
  seen INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS feedback_received_at ON feedback (received_at);
CREATE INDEX IF NOT EXISTS feedback_session_id ON feedback (session_id);
"""


def _image_url(feedback_id: str, index: int) -> str:
    return f"/api/inbox/{feedback_id}/images/{index}"


def _summary(raw: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": raw["id"],
        "received_at": raw["received_at"],
        "service_name": raw["service_name"],
        "trusted": bool(raw["trusted"]),
        "kind": raw["kind"],
        "comment": raw["comment"],
        "contact": raw["contact"],
        "session_id": raw["session_id"],
        "image_count": len(json.loads(raw["images"])),
        "seen": bool(raw["seen"]),
    }


def _detail(raw: sqlite3.Row) -> FeedbackDetail:
    names = json.loads(raw["images"])
    return FeedbackDetail(
        **_summary(raw),
        context=FeedbackContext.model_validate_json(raw["context"]),
        diagnostics=FeedbackDiagnostics.model_validate_json(raw["diagnostics"]),
        image_urls=[_image_url(raw["id"], i) for i in range(len(names))],
    )


class FeedbackStore:
    """Reports in the console's SQLite file and `image_dir`, over one connection."""

    def __init__(self, path: Path, image_dir: Path) -> None:
        if str(path) != _MEMORY_PATH:
            path.parent.mkdir(parents=True, exist_ok=True)
        self._image_dir = image_dir
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def add(
        self,
        report: FeedbackIn,
        *,
        trusted: bool,
        decoded_images: list[bytes],
    ) -> str:
        """Store `report`; image `i` is written to `{id}-{i}.{png|jpg}` first."""
        feedback_id = uuid4().hex
        names: list[str] = []
        if decoded_images:
            self._image_dir.mkdir(parents=True, exist_ok=True)
        try:
            for index, (image, data) in enumerate(
                zip(report.images, decoded_images, strict=True)
            ):
                extension = _EXTENSIONS[image.media_type]
                name = f"{feedback_id}-{index}.{extension}"
                (self._image_dir / name).write_bytes(data)
                names.append(name)
            with self._lock, self._conn:
                self._conn.execute(
                    "INSERT INTO feedback (id, received_at, service_name, trusted, "
                    "kind, comment, contact, context, diagnostics, session_id, "
                    "images) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        feedback_id,
                        datetime.now(UTC).isoformat(),
                        report.context.service_name,
                        int(trusted),
                        report.kind,
                        report.comment,
                        report.contact,
                        report.context.model_dump_json(),
                        report.diagnostics.model_dump_json(),
                        None
                        if report.context.session_id is None
                        else str(report.context.session_id),
                        json.dumps(names),
                    ),
                )
        except BaseException:
            self._unlink(names)
            raise
        return feedback_id

    def _unlink(self, names: list[str]) -> None:
        for name in names:
            with suppress(OSError):
                (self._image_dir / name).unlink()

    def list(
        self,
        kind: str | None = None,
        service_name: str | None = None,
        trusted: bool | None = None,  # noqa: FBT001 - a filter, as `kind` is
    ) -> list[FeedbackRow]:
        """Reports newest first, narrowed by the filters given."""
        clauses: list[str] = []
        params: list[object] = []
        for column, value in (
            ("kind", kind),
            ("service_name", service_name),
            ("trusted", None if trusted is None else int(trusted)),
        ):
            if value is not None:
                clauses.append(f"{column} = ?")
                params.append(value)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            raws = self._conn.execute(
                f"SELECT * FROM feedback {where} "  # noqa: S608
                "ORDER BY received_at DESC, rowid DESC",
                params,
            ).fetchall()
        return [FeedbackRow(**_summary(raw)) for raw in raws]

    def _raw(self, feedback_id: str) -> sqlite3.Row | None:
        with self._lock:
            raw: sqlite3.Row | None = self._conn.execute(
                "SELECT * FROM feedback WHERE id = ?", (feedback_id,)
            ).fetchone()
        return raw

    def get(self, feedback_id: str) -> FeedbackDetail | None:
        """The full report; `has_spans` is left False for the route to fill in."""
        raw = self._raw(feedback_id)
        return None if raw is None else _detail(raw)

    def set_seen(self, feedback_id: str, *, seen: bool) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE feedback SET seen = ? WHERE id = ?", (int(seen), feedback_id)
            )
        return cur.rowcount > 0

    def image_path(self, feedback_id: str, index: int) -> Path | None:
        raw = self._raw(feedback_id)
        if raw is None:
            return None
        names = json.loads(raw["images"])
        if not 0 <= index < len(names):
            return None
        return self._image_dir / str(names[index])

    def delete(self, feedback_id: str) -> bool:
        """Remove the row and its image files."""
        raw = self._raw(feedback_id)
        if raw is None:
            return False
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM feedback WHERE id = ?", (feedback_id,))
        self._unlink(json.loads(raw["images"]))
        return True
