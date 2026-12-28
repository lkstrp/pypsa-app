"""The run telemetry's wire schema: one frozen dataclass per event kind.

Stdlib only, because the plugin deploys this file into the workflow's
environment next to its handler. The header's shape (`ts`, `event`,
`schema_version`) must never change, or a version mismatch would be skipped as
an invalid line instead of reported.
"""

from __future__ import annotations

import dataclasses
import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

# The event stream is mandatory: a header with another version stops telemetry and
# flags the run `telemetry_missing`, it is never read as "no edges". Bump it when
# `job_info` fields change.
SCHEMA_VERSION = 2

# What `scheduler_job_id` can hold: a Slurm job id or an array task `N_M`.
EXTERNAL_JOBID = re.compile(r"[0-9]+(_[0-9]+)?")
EXTERNAL_JOBID_MAX = 64

# Enforced on the host, never in the plugin, as code in the run can write the event
# file itself.
MAX_EVENT_LINE_BYTES = 65_536
MAX_JOB_ROWS = 20_000
# Characters of a name (the `rule` column's width), a path and a free text.
NAME_MAX = 255
PATH_MAX = 4_096
TEXT_MAX = 16_384
# Entries of a file list, a job's log sections and a mapping.
LIST_MAX = 1_000
SECTIONS_MAX = 8
MAPPING_MAX = 100


@dataclass(frozen=True)
class TextLimit:
    max: int
    # Cut the start instead of the end, for text whose last line matters most.
    keep_end: bool = False


@dataclass(frozen=True)
class ListLimit:
    max: int
    item: FieldLimit | None = None


@dataclass(frozen=True)
class MappingLimit:
    max: int
    key: TextLimit | None = None
    value: TextLimit | None = None


# A nested dict limits an object's fields by name.
FieldLimit = TextLimit | ListLimit | MappingLimit | dict[str, TextLimit]

_NAME = TextLimit(NAME_MAX)
_PATH = TextLimit(PATH_MAX)
_TEXT = TextLimit(TEXT_MAX)
_TEXT_END = TextLimit(TEXT_MAX, keep_end=True)
_PATHS = ListLimit(LIST_MAX, _PATH)
_PARAMS = MappingLimit(MAPPING_MAX, key=_NAME, value=_PATH)

SECTION_LIMITS = {"path": _PATH, "tail": _TEXT_END}
SACCT_LIMITS = {"state": _NAME, "exit_code": _NAME, "reason": _NAME}

# By field name across all kinds, without `external_jobid`, as a cut id would name
# another scheduler job.
FIELD_LIMITS: dict[str, FieldLimit] = {
    "rule": _NAME,
    "benchmark": _PATH,
    "shellcmd": _TEXT,
    "reason": _TEXT,
    "message": _TEXT,
    "exception": _TEXT,
    "traceback": _TEXT_END,
    "input": _PATHS,
    "output": _PATHS,
    "log": _PATHS,
    "jobs": ListLimit(MAX_JOB_ROWS),
    "wildcards": _PARAMS,
    "resources": _PARAMS,
    # The node and link lists stay whole, as a cut node would leave dangling links.
    "rulegraph": MappingLimit(MAPPING_MAX),
    "sections": ListLimit(SECTIONS_MAX, SECTION_LIMITS),
    "sacct": SACCT_LIMITS,
}


def is_external_jobid(value: str) -> bool:
    return bool(EXTERNAL_JOBID.fullmatch(value)) and len(value) <= EXTERNAL_JOBID_MAX


@dataclass(frozen=True, kw_only=True)
class _Event:
    ts: datetime

    def __post_init__(self) -> None:
        if self.ts.tzinfo is None:
            msg = "ts must be timezone-aware"
            raise ValueError(msg)


@dataclass(frozen=True, kw_only=True)
class WorkflowStarted(_Event):
    event: Literal["workflow_started"] = "workflow_started"
    schema_version: int


@dataclass(frozen=True, kw_only=True)
class Rulegraph(_Event):
    event: Literal["rulegraph"] = "rulegraph"
    rulegraph: dict[str, Any] | None


@dataclass(frozen=True, kw_only=True)
class JobInfo(_Event):
    event: Literal["job_info"] = "job_info"
    jobid: int
    rule: str
    wildcards: dict[str, Any] | None
    resources: dict[str, Any] | None
    threads: int | None
    shellcmd: str | None
    input: list[str]
    output: list[str]
    log: list[str]
    benchmark: str | None
    reason: str | None


@dataclass(frozen=True, kw_only=True)
class JobStarted(_Event):
    event: Literal["job_started"] = "job_started"
    jobs: list[int]


@dataclass(frozen=True, kw_only=True)
class JobFinished(_Event):
    event: Literal["job_finished"] = "job_finished"
    jobid: int
    cache: Literal["hit", "stored"] | None


@dataclass(frozen=True, kw_only=True)
class Section:
    kind: Literal["rule-log", "scheduler-log"]
    path: str
    size: int
    tail: str


@dataclass(frozen=True, kw_only=True)
class Sacct:
    state: str
    exit_code: str | None
    reason: str | None


@dataclass(frozen=True, kw_only=True)
class JobError(_Event):
    event: Literal["job_error"] = "job_error"
    jobid: int
    message: str
    exception: str | None
    traceback: str | None
    log: list[str]
    external_jobid: str | None
    sections: list[Section]
    sacct: Sacct | None

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.external_jobid is not None and not is_external_jobid(
            self.external_jobid
        ):
            msg = f"external_jobid {self.external_jobid!r} is not a scheduler job id"
            raise ValueError(msg)


@dataclass(frozen=True, kw_only=True)
class Progress(_Event):
    event: Literal["progress"] = "progress"
    done: int
    total: int


@dataclass(frozen=True, kw_only=True)
class Error(_Event):
    event: Literal["error"] = "error"
    message: str
    exception: str | None


@dataclass(frozen=True, kw_only=True)
class Benchmark(_Event):
    event: Literal["benchmark"] = "benchmark"
    jobid: int
    s: float | None
    max_rss: float | None
    cpu_time: float | None
    io_in: float | None
    io_out: float | None


EVENT_TYPES: tuple[type, ...] = (
    WorkflowStarted,
    Rulegraph,
    JobInfo,
    JobStarted,
    JobFinished,
    JobError,
    Progress,
    Error,
    Benchmark,
)


def serialize(event: Any) -> str:
    """One JSON line (no newline) for `event`."""
    return json.dumps(dataclasses.asdict(event), default=datetime.isoformat)
