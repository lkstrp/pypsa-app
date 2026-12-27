"""Load the generated session span fixtures as `SpanRecord` rows.

Regenerate with `uv run python -m tests.support.console_spans` from the repo root.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path
from typing import Literal

from console.store.spans import SpanRecord

CONTENT_ID = "5e5510a0-0000-4000-8000-000000000001"
_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def load_fixture(
    name: Literal["content", "metadata", "report", "walk_content", "walk_metadata"],
) -> list[SpanRecord]:
    """The session's spans as ingested rows, ordered by `start_ns`."""
    rows = json.loads((_FIXTURES / f"session_{name}.json").read_text())
    return sorted((SpanRecord(**row) for row in rows), key=lambda r: r.start_ns)


def moved(
    spans: list[SpanRecord], session_id: str, shift_ns: int = 0
) -> list[SpanRecord]:
    """A copy of `spans` under another session id, with fresh span and trace ids."""
    old = spans[0].session_id

    def own(value: str, size: int) -> str:
        return hashlib.sha256(f"{session_id}/{value}".encode()).hexdigest()[:size]

    return [
        replace(
            row,
            span_id=own(row.span_id, 16),
            trace_id=own(row.trace_id, 32),
            parent_span_id=own(row.parent_span_id, 16) if row.parent_span_id else None,
            start_ns=row.start_ns + shift_ns,
            end_ns=row.end_ns + shift_ns,
            session_id=session_id,
            attributes={
                k: session_id if v == old else v for k, v in row.attributes.items()
            },
        )
        for row in spans
    ]
