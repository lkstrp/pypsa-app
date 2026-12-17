"""Single-range ``Range`` header handling."""

from __future__ import annotations

import re
from typing import Literal

_RANGE = re.compile(r"^bytes=(\d*)-(\d*)$")
# No file is this long, and int() refuses decimal strings past ~4300 digits.
_HUGE = 1 << 63
_MAX_DIGITS = 19


def _bound(digits: str) -> int:
    digits = digits.lstrip("0")
    return int(digits or "0") if len(digits) <= _MAX_DIGITS else _HUGE


def parse_range(  # noqa: PLR0911
    header: str | None, size: int
) -> tuple[int, int] | Literal["unsatisfiable"] | None:
    """Return the inclusive byte range to serve, None for the full body.

    Multi-range and malformed headers are ignored, as the spec allows.
    """
    if not header:
        return None
    match = _RANGE.match(header.strip())
    if match is None:
        return None
    first, last = match.groups()
    if not first and not last:
        return None
    if not first:
        suffix = _bound(last)
        if suffix == 0 or size == 0:
            return "unsatisfiable"
        return max(size - suffix, 0), size - 1
    start = _bound(first)
    stop = _bound(last) if last else None
    end = min(stop, size - 1) if stop is not None else size - 1
    if start >= size or (stop is not None and stop < start):
        return "unsatisfiable"
    return start, end
