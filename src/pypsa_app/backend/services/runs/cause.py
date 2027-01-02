"""Cause extraction and classification for a failed job.

`cause_line` picks the one line that names the failure out of log text;
`classify` files a failure under a `RunJobCauseClass` from the exception, the
traceback and log tails, and the scheduler's verdict.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pypsa_app.backend.models import RunJobCauseClass
from pypsa_app.backend.services.runs.compute.kinds.base import KindCause
from pypsa_app.backend.services.runs.compute.kinds.registry import kind_for

if TYPE_CHECKING:
    from collections.abc import Sequence

DATA_HOSTS: tuple[str, ...] = (
    "zenodo.org",
    "github.com",
    "githubusercontent.com",
    "copernicus.eu",
    "ecmwf.int",
    "europa.eu",
    "entsoe.eu",
    "naturalearthdata.com",
    "worldbank.org",
    "openstreetmap.org",
    "overpass-api.de",
    "geofabrik.de",
    "gebco.net",
    "nrel.gov",
    "irena.org",
)

_TRACEBACK_MARKER = "Traceback (most recent call last):"
_EXCEPTION_LINE = re.compile(r"[A-Za-z_][\w.]*: \S")
_FRAMELESS_HEAD = re.compile(r"([A-Za-z_][\w.]*(?:Error|Exception)):\s*(.*)")
_TRANSIENT_STATUS = re.compile(
    r"\b5\d\d\b|Server Error|Bad Gateway|Gateway Time-?out|Service Unavailable"
    r"|Max retries exceeded|Connection reset by peer|Read timed out"
    r"|Temporary failure in name resolution",
)
_SOLVER = re.compile(
    r"Optimization failed|termination condition|infeasible|unbounded|GurobiError"
    r"|Solver status|solver .{0,200} not (found|available)",
    re.IGNORECASE,
)
# Environment setup failures, on any kind of backend.
_ENV_INFRA = re.compile(
    r"Lmod has detected|module: command not found|Unable to locate a modulefile"
)


@dataclass(frozen=True)
class SchedulerVerdict:
    """The scheduler's own account of how a job ended."""

    job_id: str
    state: str
    exit_code: str | None
    reason: str | None


@dataclass(frozen=True)
class Classification:
    cause: str | None
    cause_class: RunJobCauseClass


def _frameless_cause(lines: list[str]) -> str | None:
    """Return the last `XError:` block head, its message inline or on the next line."""
    for index in range(len(lines) - 1, -1, -1):
        head = _FRAMELESS_HEAD.fullmatch(lines[index].strip())
        if head is None:
            continue
        message = head.group(2).strip()
        if not message:
            message = next(
                (line.strip() for line in lines[index + 1 :] if line.strip()), ""
            )
        if message:
            return f"{head.group(1)}: {message}"
    return None


def _cause_line(text: str, kill_line: str | None) -> str | None:
    """Return the last exception line after the final traceback.

    Else `kill_line`, else the last frameless `XError:` block.
    """
    lines = text.splitlines()
    for index in range(len(lines) - 1, -1, -1):
        if lines[index].startswith(_TRACEBACK_MARKER):
            for line in reversed(lines[index + 1 :]):
                if _EXCEPTION_LINE.match(line):
                    return line.strip()
            break
    return kill_line or _frameless_cause(lines)


def cause_line(text: str) -> str | None:
    """Return the last exception line after the final traceback.

    Else the last frameless `XError:` block.
    """
    return _cause_line(text, None)


def _external_transient(texts: Sequence[str]) -> bool:
    return any(
        any(host in line for host in DATA_HOSTS) and _TRANSIENT_STATUS.search(line)
        for text in texts
        for line in text.splitlines()
    )


def _cause_class(
    texts: Sequence[str], kind_cause: KindCause, cause_lines: Sequence[str]
) -> RunJobCauseClass:
    if kind_cause.override is not None:
        return kind_cause.override
    if _external_transient(cause_lines or texts):
        return RunJobCauseClass.EXTERNAL_TRANSIENT
    if any(_SOLVER.search(t) for t in texts):
        return RunJobCauseClass.SOLVER
    if kind_cause.fallback is not None:
        return kind_cause.fallback
    if any(_ENV_INFRA.search(t) for t in texts):
        return RunJobCauseClass.SCHEDULER_INFRA
    return RunJobCauseClass.UNKNOWN


def classify(
    *,
    exception: str | None,
    traceback: str | None,
    tails: Sequence[str],
    verdict: SchedulerVerdict | None,
    kind: str | None,
) -> Classification:
    """Return the cause line and class of one failed job on a backend of `kind`."""
    backend_kind = None if kind is None else kind_for(kind)
    texts = [traceback or "", *tails]
    reading = (
        KindCause()
        if backend_kind is None
        else backend_kind.classify_failure("\n".join(texts), verdict)
    )
    # A kill line ranks per tail, below that tail's traceback.
    tail_lines = [
        _cause_line(
            tail,
            None
            if backend_kind is None
            else backend_kind.classify_failure(tail, verdict).kill_line,
        )
        for tail in tails
    ]
    cause = exception or next((line for line in tail_lines if line), None)
    cause = cause or reading.verdict_line
    # A wrapper exception hides the real error in a rule-log tail, so rule 4
    # looks at every cause line, never retry warnings.
    cause_lines = [
        line for line in (exception, *tail_lines, reading.verdict_line) if line
    ]
    return Classification(cause or None, _cause_class(texts, reading, cause_lines))
