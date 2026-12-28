"""The chart size limits.

These are the most rows a chart's statistics result may have before it must be
narrowed, and the most panels a facet may draw.
"""

from __future__ import annotations

from pypsa_app.backend.errors import UnprocessableError

MAX_ROWS = 100_000
MAX_PANELS = 9
MAX_SANKEY_NODES = 1_000
MAX_SANKEY_EDGES = 10_000


def require_within_row_limit(rows: int) -> None:
    """Raise `UnprocessableError` when a result of `rows` rows is above `MAX_ROWS`."""
    if rows > MAX_ROWS:
        msg = (
            f"the result has {rows} rows, above the {MAX_ROWS} limit; "
            "group or filter it further"
        )
        raise UnprocessableError(msg)


def require_drawable(count: int, noun: str, column: str, limit: int) -> None:
    """Raise `UnprocessableError` when `column` holds more than `limit` values."""
    if count > limit:
        msg = (
            f"{count} {noun} on {column!r} exceed the {limit} a chart "
            f"draws; filter {column} to fewer values"
        )
        raise UnprocessableError(msg)
