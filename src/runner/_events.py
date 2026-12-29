"""Parse the JSONL event stream the logger plugin writes."""

from __future__ import annotations

import itertools
import logging
import operator
from dataclasses import dataclass
from typing import Annotated, Any

from pydantic import ConfigDict, Field, TypeAdapter, ValidationError
from pydantic_core import from_json

from runner.plugin.snakemake_logger_plugin_pypsa_app import exception_line
from runner.plugin.snakemake_logger_plugin_pypsa_app.events import (
    FIELD_LIMITS,
    MAX_EVENT_LINE_BYTES,
    MAX_JOB_ROWS,
    SCHEMA_VERSION,
    Benchmark,
    Error,
    FieldLimit,
    JobError,
    JobFinished,
    JobInfo,
    JobStarted,
    ListLimit,
    MappingLimit,
    Progress,
    Rulegraph,
    Sacct,
    Section,
    TextLimit,
    WorkflowStarted,
    serialize,
)

logger = logging.getLogger(__name__)

RunEvent = (
    WorkflowStarted
    | Rulegraph
    | JobInfo
    | JobStarted
    | JobFinished
    | JobError
    | Progress
    | Error
    | Benchmark
)

_ADAPTER: TypeAdapter[RunEvent] = TypeAdapter(
    Annotated[RunEvent, Field(discriminator="event")],
    config=ConfigDict(extra="forbid"),
)


@dataclass(frozen=True)
class ParsedEvents:
    """The events of a chunk, and how much of it was dropped."""

    events: list[RunEvent]
    # One per skipped line, and one per cut field of a kept event.
    dropped: int


def _cut(value: Any, limit: FieldLimit | None) -> Any:
    """Return `value` within `limit`, the same object when nothing was cut.

    A value of another type than the limit's passes through for validation to refuse.
    """
    match limit, value:
        case TextLimit(), str() if len(value) > limit.max:
            return value[-limit.max :] if limit.keep_end else value[: limit.max]
        case ListLimit(), list():
            kept = [_cut(item, limit.item) for item in value[: limit.max]]
            same = len(kept) == len(value) and all(map(operator.is_, kept, value))
            return value if same else kept
        case MappingLimit(), dict():
            pairs = [
                (_cut(key, limit.key), _cut(item, limit.value))
                for key, item in itertools.islice(value.items(), limit.max)
            ]
        case dict(), dict():
            pairs = [(key, _cut(item, limit.get(key))) for key, item in value.items()]
        case _:
            return value
    same = len(pairs) == len(value) and all(
        key is old_key and item is old_item
        for (key, item), (old_key, old_item) in zip(pairs, value.items(), strict=True)
    )
    return value if same else dict(pairs)


def _parse_line(line: str) -> tuple[RunEvent, int]:
    """Return the line's event and how many of its fields were cut.

    Raises `ValueError` for a line that is oversized or no valid event.
    """
    # A lone surrogate becomes invalid UTF-8, which `from_json` refuses.
    data = line.encode("utf-8", "surrogatepass")
    if len(data) > MAX_EVENT_LINE_BYTES:
        msg = f"{len(data)} bytes, the limit is {MAX_EVENT_LINE_BYTES}"
        raise ValueError(msg)
    # Unlike `json.loads`, this refuses deep nesting with a `ValueError`.
    raw = from_json(data)
    if not isinstance(raw, dict):
        return _ADAPTER.validate_python(raw), 0
    trimmed = {name: _cut(value, FIELD_LIMITS.get(name)) for name, value in raw.items()}
    cut = sum(trimmed[name] is not value for name, value in raw.items())
    return _ADAPTER.validate_python(trimmed), cut


def _reason(exc: ValueError) -> str:
    if not isinstance(exc, ValidationError):
        return str(exc)
    first = exc.errors()[0]
    loc = ".".join(map(str, first["loc"]))
    return f"{first['type']} at {loc}" if loc else first["msg"]


def parse_events(text: str) -> ParsedEvents:
    """Validate one event per non-empty line, cutting each field to its limit.

    An oversized or invalid line is skipped, and one WARNING per call sums them up.
    Never raises, since the events file may be read mid-write.
    """
    events: list[RunEvent] = []
    dropped = invalid = 0
    first_invalid = (0, "")
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            event, cut = _parse_line(line)
        except ValueError as exc:
            dropped += 1
            invalid += 1
            if invalid == 1:
                first_invalid = (lineno, _reason(exc))
        else:
            events.append(event)
            dropped += cut
    if invalid:
        logger.warning(
            "Skipped %d invalid event line(s), the first on line %d: %s",
            invalid,
            *first_invalid,
        )
    return ParsedEvents(events, dropped)


__all__ = [
    "MAX_JOB_ROWS",
    "SCHEMA_VERSION",
    "Benchmark",
    "Error",
    "JobError",
    "JobFinished",
    "JobInfo",
    "JobStarted",
    "ParsedEvents",
    "Progress",
    "Rulegraph",
    "RunEvent",
    "Sacct",
    "Section",
    "WorkflowStarted",
    "exception_line",
    "parse_events",
    "serialize",
]
