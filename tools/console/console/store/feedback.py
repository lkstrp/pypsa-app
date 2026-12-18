"""The console's feedback inbox: reports and screenshots, never swept with spans."""

from __future__ import annotations

import json
from contextlib import suppress
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import quote
from uuid import uuid4

from pydantic import BaseModel, Field

from console.store.reports import (
    FeedbackContext,
    FeedbackDiagnostics,
    FeedbackIn,
)

if TYPE_CHECKING:
    import builtins
    import sqlite3
    from pathlib import Path

    from console.store.db import Database


class FeedbackRow(BaseModel):
    """A report as the inbox list shows it."""

    id: str
    received_at: str
    service_name: str
    trusted: bool
    kind: Literal["bug", "idea", "other"]
    comment: str
    contact: str | None = None
    session_id: str | None = None
    image_count: int = 0
    seen: bool = False
    origin: Literal["dialog", "assistant"] | None = None
    reporter: str | None = None
    status: Literal["untriaged", "filed", "dismissed"] = "untriaged"
    issue: int | None = None
    note: str | None = None
    # Whether the session has spans to link to, filled in by the route.
    has_spans: bool = False


class FeedbackDetail(FeedbackRow):
    """A full report."""

    context: FeedbackContext
    diagnostics: FeedbackDiagnostics
    image_urls: list[str] = Field(default_factory=list)


_EXTENSIONS = {"image/png": "png", "image/jpeg": "jpg"}


def _image_url(feedback_id: str, index: int) -> str:
    return f"/api/inbox/{quote(feedback_id, safe='')}/images/{index}"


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
        "origin": raw["origin"],
        "reporter": raw["reporter"],
        "status": raw["status"],
        "issue": raw["issue"],
        "note": raw["note"],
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
    """Reports in the shared database and screenshots in `image_dir`."""

    def __init__(self, db: Database, image_dir: Path) -> None:
        self._image_dir = image_dir
        self._lock = db.lock
        self._conn = db.conn

    def add(
        self,
        report: FeedbackIn,
        *,
        trusted: bool,
        decoded_images: builtins.list[bytes],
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
                    "images, origin, reporter) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
                        report.origin,
                        report.context.reporter,
                    ),
                )
        except BaseException:
            self._unlink(names)
            raise
        return feedback_id

    def _unlink(self, names: builtins.list[str]) -> None:
        for name in names:
            with suppress(OSError):
                (self._image_dir / name).unlink()

    def list(
        self,
        kind: str | None = None,
        service_name: str | None = None,
        trusted: bool | None = None,  # noqa: FBT001 - a filter, as `kind` is
        status: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> builtins.list[FeedbackRow]:
        """Return reports newest first, narrowed by the filters, then paged."""
        clauses: list[str] = []
        params: list[object] = []
        for column, value in (
            ("kind", kind),
            ("service_name", service_name),
            ("trusted", None if trusted is None else int(trusted)),
            ("status", status),
        ):
            if value is not None:
                clauses.append(f"{column} = ?")
                params.append(value)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            raws = self._conn.execute(
                f"SELECT * FROM feedback {where} "  # noqa: S608
                "ORDER BY received_at DESC, rowid DESC LIMIT ? OFFSET ?",
                [*params, -1 if limit is None else limit, offset],
            ).fetchall()
        return [FeedbackRow(**_summary(raw)) for raw in raws]

    def set_triage(
        self,
        feedback_id: str,
        *,
        status: Literal["untriaged", "filed", "dismissed"],
        issue: int | None,
        note: str | None,
    ) -> bool:
        """Write status, issue and note together, returning False for an unknown id."""
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE feedback SET status = ?, issue = ?, note = ? WHERE id = ?",
                (status, issue, note, feedback_id),
            )
        return cur.rowcount > 0

    def untrusted_senders_since(self, cutoff: datetime) -> int:
        """Distinct sources of untrusted reports received at or after `cutoff`."""
        with self._lock:
            raw = self._conn.execute(
                "SELECT COUNT(DISTINCT service_name) FROM feedback "
                "WHERE trusted = 0 AND received_at >= ?",
                (cutoff.isoformat(),),
            ).fetchone()
        return int(raw[0])

    def _raw(self, feedback_id: str) -> sqlite3.Row | None:
        with self._lock:
            raw: sqlite3.Row | None = self._conn.execute(
                "SELECT * FROM feedback WHERE id = ?", (feedback_id,)
            ).fetchone()
        return raw

    def get(self, feedback_id: str) -> FeedbackDetail | None:
        """Return the full report.

        `has_spans` is left False for the route to fill in.
        """
        raw = self._raw(feedback_id)
        return None if raw is None else _detail(raw)

    def unseen_count(self) -> int:
        with self._lock:
            raw = self._conn.execute(
                "SELECT COUNT(*) FROM feedback WHERE seen = 0"
            ).fetchone()
        return int(raw[0])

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
