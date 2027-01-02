"""Summarises a failed run's jobs for the assistant.

``failed_jobs_block`` renders the ``Failed jobs:`` block a failed run's report
leads with, shown to the agent: one line per distinct exception, the innermost
traceback frame beside it, and the tail of a job's ``log:`` file when the job
raised no in-process exception. ``status_failed_jobs`` is the capped
drill-down list the agent run-status route returns.
"""

from __future__ import annotations

import logging
import os
import re
from typing import TYPE_CHECKING

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import RunJobCauseClass
from pypsa_app.backend.schemas.run import RunJobFailure
from pypsa_app.backend.services.runs.cause import cause_line
from pypsa_app.backend.services.runs.evidence import (
    starts_with_evidence,
    starts_with_tail,
)
from pypsa_app.backend.services.runs.record import failed_jobs_of
from pypsa_app.backend.utils.text import cut
from pypsa_app.backend.workdir.tree import open_workdir_file
from runner import exception_line

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pypsa_app.backend.models import Project, Run, RunJob

logger = logging.getLogger(__name__)

BLOCK_MAX_LINES = 5
LINE_MAX_CHARS = 200
LINE_NUMBER_MAX_CHARS = 12
GROUP_MAX_RULES = 10
LOG_TAIL_LINES = 10
LOG_TAIL_MAX_CHARS = 1500
# Read at most this much from the end of a job log, enough for the tail.
_LOG_READ_WINDOW = LOG_TAIL_MAX_CHARS * 8
STATUS_MAX_JOBS = 20
# Above the largest evidence traceback: python traceback, 4 tails of 4096 bytes
# with headers, and the scheduler verdict.
STATUS_TRACEBACK_MAX_CHARS = 24000

# Matches a traceback frame or `format_error`'s ` in file "F", line N` header,
# so a Snakefile error without frames still points at its line.
_FRAME = re.compile(r'[Ff]ile "([^"]+)", line (\d+)')


def innermost_frame(traceback: str) -> str | None:
    """``file:line`` of a traceback's last frame, or None when none parses."""
    frames = _FRAME.findall(traceback)
    if not frames:
        return None
    file, line = frames[-1]
    return f"{file}:{line}"


def failure_line(job: RunJob) -> str | None:
    """Return the line naming why ``job`` failed, None when nothing explains it."""
    if job.cause:
        return job.cause
    traceback = job.traceback
    if traceback is None:
        return None
    if starts_with_tail(traceback):
        return cause_line(traceback)
    return exception_line(traceback)


def _job_label(job: RunJob) -> str:
    wildcards = job.wildcards or {}
    label = job.rule
    if wildcards:
        label += "[" + ",".join(f"{k}={v}" for k, v in wildcards.items()) + "]"
    return f"{cut(label, LINE_MAX_CHARS)} (jobid {job.snakemake_job_id})"


def _log_tail(project: Project, job: RunJob) -> str | None:
    """Return the last lines of a job's ``log:`` file, None when it can't be read."""
    if not job.log_path:
        return None
    try:
        with open_workdir_file(project, job.log_path) as handle:
            size = os.fstat(handle.fileno()).st_size
            handle.seek(max(0, size - _LOG_READ_WINDOW))
            text = handle.read(_LOG_READ_WINDOW).decode("utf-8", errors="replace")
    except (DomainError, OSError):
        logger.debug("No log tail for job %s", job.id, exc_info=True)
        return None
    return _last_lines(text)


def _last_lines(text: str) -> str | None:
    tail = "\n".join(text.splitlines()[-LOG_TAIL_LINES:])[-LOG_TAIL_MAX_CHARS:]
    return tail.strip() or None


def _unexplained_entry(project: Project, job: RunJob) -> str:
    text = f"{_job_label(job)}: no exception captured"
    traceback = job.traceback or ""
    if starts_with_evidence(traceback):
        stored = _last_lines(traceback)
        if stored is not None:
            rows = "\n".join(f"    {row}" for row in stored.splitlines())
            return f"{text}\n  stored evidence:\n{rows}"
    tail = _log_tail(project, job)
    if tail is not None:
        rows = "\n".join(f"    {row}" for row in tail.splitlines())
        text += f"\n  tail of {cut(job.log_path, LINE_MAX_CHARS)}:\n{rows}"
    return text


def _group_entry(jobs: list[RunJob]) -> str:
    head = jobs[0]
    traceback = head.traceback or ""
    cause_class = head.cause_class
    tag = (
        f" [{cause_class}]"
        if cause_class is not None and cause_class != RunJobCauseClass.UNKNOWN
        else ""
    )
    line = cut(failure_line(head), LINE_MAX_CHARS)
    text = f"{_job_label(head)}{tag}: {line}"
    frame = innermost_frame(traceback)
    if frame is not None:
        file, _, number = frame.rpartition(":")
        text += f" @ {cut(file, LINE_MAX_CHARS)}:{cut(number, LINE_NUMBER_MAX_CHARS)}"
    if len(jobs) > 1:
        rules = ", ".join(cut(j.rule, LINE_MAX_CHARS) for j in jobs[:GROUP_MAX_RULES])
        if len(jobs) > GROUP_MAX_RULES:
            rules += f" +{len(jobs) - GROUP_MAX_RULES} more"
        text += f" ({len(jobs)} jobs: {rules})"
    return text


def _entries(jobs: Sequence[RunJob]) -> list[list[RunJob]]:
    """``jobs`` in first-failed order, those sharing an exception line grouped."""
    groups: dict[str, list[RunJob]] = {}
    entries: list[list[RunJob]] = []
    for job in jobs:
        line = failure_line(job)
        if line is None:
            entries.append([job])
        elif line in groups:
            groups[line].append(job)
        else:
            groups[line] = [job]
            entries.append(groups[line])
    return entries


def failed_jobs_block(project: Project, jobs: Sequence[RunJob]) -> str | None:
    """Return the ``Failed jobs:`` block for ``jobs``, None when there are none."""
    entries = _entries(jobs)
    if not entries:
        return None
    lines = ["Failed jobs:"]
    for entry in entries[:BLOCK_MAX_LINES]:
        text = (
            _group_entry(entry)
            if failure_line(entry[0]) is not None
            else _unexplained_entry(project, entry[0])
        )
        lines.append(f"- {text}")
    hidden = sum(len(entry) for entry in entries[BLOCK_MAX_LINES:])
    if hidden:
        lines.append(f"+{hidden} more failed jobs")
    return "\n".join(lines)


def status_failed_jobs(run: Run) -> list[RunJobFailure]:
    """Every failed job, earliest first, capped in count and traceback size."""
    failures: list[RunJobFailure] = []
    for job in failed_jobs_of(run)[:STATUS_MAX_JOBS]:
        failure = RunJobFailure.model_validate(job)
        if failure.traceback is not None:
            failure.traceback = failure.traceback[-STATUS_TRACEBACK_MAX_CHARS:]
        failures.append(failure)
    return failures
