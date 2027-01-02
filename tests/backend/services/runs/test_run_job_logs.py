"""Unit tests for `services/runs/job_logs.py`.

`enrich_failed_jobs` runs against a dict-backed fake `ComputeBackend`
(workdir-relative path to file text) and unsaved `RunJob` rows, so neither a
database nor a real workdir is involved.
"""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.models import RunJob, RunJobCauseClass, RunJobStatus
from pypsa_app.backend.observability.correlation import bound
from pypsa_app.backend.observability.logging import ContextFilter
from pypsa_app.backend.services.runs import job_logs
from pypsa_app.backend.services.runs.cause import (
    _SOLVER,
    SchedulerVerdict,
    cause_line,
    classify,
)
from pypsa_app.backend.services.runs.compute.kinds.slurm_ssh import _KILL
from pypsa_app.backend.services.runs.compute.mirror import HubMirror
from pypsa_app.backend.services.runs.job_logs import (
    MAX_LOG_FILES,
    TAIL_BYTES,
    enrich_failed_jobs,
)
from pypsa_app.backend.services.runs.record import FailedJobLogs
from tests.support import evidence
from tests.support.cpu import best_cpu_ms
from tests.support.fifo import call_without_blocking
from tests.support.folder_swap import swap_on_open

if TYPE_CHECKING:
    import re
    from collections.abc import Iterator
    from pathlib import Path

WORKDIR = "/data/projects/p1"
GENERIC = "Error in rule solve:"
EVENT_TEXT_MAX = 16_384  # characters the host keeps of a traceback or a tail


class _Files:
    """Just the `read_workdir_tail` slice of `ComputeBackend`."""

    def __init__(self, files: dict[str, str | Exception]) -> None:
        self.files = files
        self.calls: list[tuple[str, str, int]] = []

    async def workdir_relative(self, workdir: str, path: str) -> str | None:
        if not path.startswith("/"):
            return path
        for prefix in (f"{workdir}/", "/scratch/me/pypsa-app/p1-0123abcd/"):
            if path.startswith(prefix):
                return path[len(prefix) :]
        return None

    async def read_workdir_tail(
        self, workdir: str, path: str, limit: int
    ) -> str | None:
        self.calls.append((workdir, path, limit))
        entry = self.files.get(path)
        if isinstance(entry, Exception):
            raise entry
        return entry


@pytest.fixture(autouse=True)
def _correlated_records(caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    """Stamp captured records with the bound ids, as the app's handlers do."""
    context_filter = ContextFilter()
    caplog.handler.addFilter(context_filter)
    yield
    caplog.handler.removeFilter(context_filter)


def _failure(*paths: str, traceback: str | None = None) -> FailedJobLogs:
    job = RunJob(
        run_id=uuid.uuid4(),
        snakemake_job_id=1,
        rule="solve",
        status=RunJobStatus.FAILED,
        error_message=GENERIC,
        traceback=traceback,
    )
    return FailedJobLogs(
        job=job, log_paths=list(paths), exception=None, message=GENERIC
    )


async def test_sections_land_in_traceback_with_relative_headers() -> None:
    files = _Files({"logs/solve.log": "line a\nline b"})
    failure = _failure("logs/solve.log")

    await enrich_failed_jobs(files, WORKDIR, [failure], "slurm-ssh")

    assert failure.job.traceback == (
        f"== tail of logs/solve.log (last {TAIL_BYTES} bytes) ==\nline a\nline b"
    )
    assert files.calls == [(WORKDIR, "logs/solve.log", TAIL_BYTES)]


@pytest.mark.parametrize(
    "path",
    [
        pytest.param(f"{WORKDIR}/logs/solve.log", id="absolute-inside-the-workdir"),
        pytest.param(
            "/scratch/me/pypsa-app/p1-0123abcd/logs/solve.log", id="cluster-mirror"
        ),
    ],
)
async def test_an_absolute_log_path_is_relativized_before_it_is_stored(
    path: str,
) -> None:
    files = _Files({"logs/solve.log": "boom"})
    failure = _failure(path)

    await enrich_failed_jobs(files, WORKDIR, [failure], "slurm-ssh")

    assert failure.job.traceback.startswith("== tail of logs/solve.log ")
    assert "/scratch" not in failure.job.traceback


async def test_python_traceback_cause_leads_the_error_message() -> None:
    log = (
        "noise\nTraceback (most recent call last):\n"
        '  File "x.py", line 1, in <module>\n    boom()\n'
        "ValueError: infeasible model\n"
    )
    failure = _failure("logs/solve.log")

    await enrich_failed_jobs(
        _Files({"logs/solve.log": log}), WORKDIR, [failure], "slurm-ssh"
    )

    assert failure.job.error_message == f"ValueError: infeasible model\n{GENERIC}"


async def test_slurm_oom_line_is_found_in_a_second_section() -> None:
    files = _Files(
        {
            "logs/solve.log": "nothing useful",
            "logs/slurm.out": "slurmstepd: error: Detected 1 oom_kill event\n",
        }
    )
    failure = _failure("logs/solve.log", "logs/slurm.out")

    await enrich_failed_jobs(files, WORKDIR, [failure], "slurm-ssh")

    assert failure.job.error_message == (
        f"slurmstepd: error: Detected 1 oom_kill event\n{GENERIC}"
    )
    assert "== tail of logs/slurm.out" in failure.job.traceback


async def test_unreadable_file_is_skipped_and_the_rest_kept() -> None:
    files = _Files({"logs/b.log": "kept"})
    failure = _failure("logs/a.log", "logs/b.log")

    await enrich_failed_jobs(files, WORKDIR, [failure], "slurm-ssh")

    assert "logs/a.log" not in failure.job.traceback
    assert failure.job.traceback.endswith("kept")


async def test_nothing_readable_leaves_traceback_none() -> None:
    failure = _failure("logs/a.log")

    await enrich_failed_jobs(_Files({}), WORKDIR, [failure], "slurm-ssh")

    assert failure.job.traceback is None
    assert failure.job.error_message == GENERIC


async def test_no_log_paths_means_no_fetch() -> None:
    files = _Files({})

    await enrich_failed_jobs(files, WORKDIR, [_failure()], "slurm-ssh")

    assert files.calls == []


async def test_traceback_already_set_is_not_refetched() -> None:
    files = _Files({"logs/a.log": "x"})
    failure = _failure("logs/a.log", traceback="kept")

    await enrich_failed_jobs(files, WORKDIR, [failure], "slurm-ssh")

    assert files.calls == []
    assert failure.job.traceback == "kept"


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(UnavailableError("ssh down"), id="compute-error"),
        pytest.param(PermissionError("denied"), id="os-error"),
    ],
)
async def test_a_read_error_logs_a_warning_and_stops_the_batch(
    caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    files = _Files({"logs/a.log": error, "logs/b.log": "x"})
    first, second = _failure("logs/a.log"), _failure("logs/b.log")

    with caplog.at_level(logging.WARNING), bound(run_id=first.job.run_id):
        await enrich_failed_jobs(files, WORKDIR, [first, second], "slurm-ssh")

    assert first.job.traceback is None
    assert second.job.traceback is None
    assert [c[1] for c in files.calls] == ["logs/a.log"]
    assert any(
        r.levelname == "WARNING"
        and r.exc_info
        and getattr(r, "run_id", None) == str(first.job.run_id)
        for r in caplog.records
    )


async def test_rows_enriched_before_a_compute_error_keep_their_values() -> None:
    files = _Files({"logs/a.log": "ok", "logs/b.log": UnavailableError("down")})
    first, second = _failure("logs/a.log"), _failure("logs/b.log")

    await enrich_failed_jobs(files, WORKDIR, [first, second], "slurm-ssh")

    assert first.job.traceback is not None
    assert second.job.traceback is None


async def test_more_than_the_cap_keeps_the_first_two_and_the_last() -> None:
    names = [f"logs/{i}.log" for i in range(5)]
    files = _Files({n: n for n in names})
    failure = _failure(*names)

    await enrich_failed_jobs(files, WORKDIR, [failure], "slurm-ssh")

    assert MAX_LOG_FILES == 3
    assert [c[1] for c in files.calls] == [names[0], names[1], names[4]]


async def test_budget_exceeded_stops_the_batch_and_warns(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = _Files({"logs/a.log": "a", "logs/b.log": "b", "logs/c.log": "c"})
    failures = [_failure(f"logs/{n}.log") for n in "abc"]
    clock = iter([0.0, 1.0, 2.0, job_logs.ENRICH_BUDGET_SECONDS + 1, 1000.0, 1000.0])

    monkeypatch.setattr(
        job_logs, "time", SimpleNamespace(monotonic=lambda: next(clock))
    )
    with caplog.at_level(logging.WARNING), bound(run_id=failures[1].job.run_id):
        await enrich_failed_jobs(files, WORKDIR, failures, "slurm-ssh")

    assert failures[0].job.traceback is not None
    assert failures[1].job.traceback is None
    assert failures[2].job.traceback is None
    assert [c[1] for c in files.calls] == ["logs/a.log"]
    assert any(
        r.levelname == "WARNING"
        and getattr(r, "run_id", None) == str(failures[1].job.run_id)
        and getattr(r, "skipped", None) == 2
        for r in caplog.records
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param(
            "Traceback (most recent call last):\n  File 'a'\nKeyError: 'old'\n"
            "Traceback (most recent call last):\n  File 'b'\nValueError: new\n",
            "ValueError: new",
            id="last-unindented-line-after-the-final-marker",
        ),
        pytest.param(
            "Traceback (most recent call last):\n  File 'a'\nKeyError: 'k'\n\n"
            "During handling of the above exception, another exception occurred:\n\n"
            "Traceback (most recent call last):\n  File 'b'\nRuntimeError: wrapped\n",
            "RuntimeError: wrapped",
            id="chained-exception-takes-the-last",
        ),
        pytest.param("all fine\nstill fine", None, id="nothing-recognisable"),
        pytest.param(
            evidence.SCHEDULER_LOG_ZENODO_504,
            evidence.ZENODO_CAUSE,
            id="frameless-block",
        ),
        pytest.param(
            "start\nMissingInputException: no such file\n",
            "MissingInputException: no such file",
            id="inline-frameless-error",
        ),
        pytest.param(
            "WorkflowError:\nearly problem\n"
            "Traceback (most recent call last):\n"
            '  File "x.py", line 1\n'
            "ValueError: later\n",
            "ValueError: later",
            id="traceback-wins-over-earlier-frameless-block",
        ),
    ],
)
def test_cause_line(text: str, expected: str | None) -> None:
    assert cause_line(text) == expected


@pytest.mark.parametrize(
    "line",
    [
        "slurmstepd: error: Detected 1 oom-kill event",
        "Out of memory: killed process",
        "JOB 5 CANCELLED AT 2026-01-01 DUE TO TIME LIMIT",
        "slurmstepd: error: *** JOB 5 ON n1 CANCELLED AT 2026-01-01 ***",
    ],
)
def test_slurm_kill_patterns(line: str) -> None:
    result = classify(
        exception=None,
        traceback=None,
        tails=[f"start\n{line}\nend"],
        verdict=None,
        kind="slurm-ssh",
    )
    assert result.cause == line
    assert cause_line(f"start\n{line}\nend") is None


async def test_budget_exceeded_mid_job_stops_before_the_next_file(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = _Files({"logs/a.log": "a", "logs/b.log": "b"})
    failure = _failure("logs/a.log", "logs/b.log")
    clock = iter([0.0, 1.0, 2.0, job_logs.ENRICH_BUDGET_SECONDS + 1, 1000.0])

    monkeypatch.setattr(
        job_logs, "time", SimpleNamespace(monotonic=lambda: next(clock))
    )
    with caplog.at_level(logging.WARNING), bound(run_id=failure.job.run_id):
        await enrich_failed_jobs(
            files, WORKDIR, [failure, _failure("logs/b.log")], "slurm-ssh"
        )

    assert [c[1] for c in files.calls] == ["logs/a.log"]
    assert failure.job.traceback is not None
    assert "logs/b.log" not in failure.job.traceback
    assert any(
        r.levelname == "WARNING"
        and getattr(r, "run_id", None) == str(failure.job.run_id)
        for r in caplog.records
    )


def test_recovered_retry_line_does_not_hide_a_solver_failure() -> None:
    tail = (
        "WARNING urllib3: Retrying (github.com) after 'Read timed out'\n"
        "Downloading https://zenodo.org/records/512 done\n"
        + evidence.RULE_LOG_SOLVER_INFEASIBLE
    )
    result = classify(
        exception=None, traceback=None, tails=[tail], verdict=None, kind="slurm-ssh"
    )

    assert result.cause_class == RunJobCauseClass.SOLVER


def test_transient_rule_tests_only_the_cause_line_when_there_is_one() -> None:
    tail = "Read timed out: github.com 503\n" + evidence.RULE_LOG_SOLVER_INFEASIBLE
    result = classify(
        exception="ValueError: Optimization failed: infeasible",
        traceback=None,
        tails=[tail],
        verdict=None,
        kind="slurm-ssh",
    )

    assert result.cause_class == RunJobCauseClass.SOLVER


async def test_scraped_oom_tail_sets_the_cause_class() -> None:
    files = _Files({"logs/slurm.out": evidence.RULE_LOG_OOM})
    failure = _failure("logs/slurm.out")

    await enrich_failed_jobs(files, WORKDIR, [failure], "slurm-ssh")

    assert failure.job.cause_class == RunJobCauseClass.RESOURCE_KILL


async def test_nothing_readable_leaves_cause_class_unset() -> None:
    failure = _failure("logs/missing.log")

    await enrich_failed_jobs(_Files({}), WORKDIR, [failure], "slurm-ssh")

    assert failure.job.cause_class is None


def _classify(tail: str, kind: str | None, **extra: object):
    return classify(
        exception=None, traceback=None, tails=[tail], verdict=None, kind=kind, **extra
    )


def test_slurm_kind_reads_an_oom_log_as_a_resource_kill() -> None:
    result = _classify(evidence.RULE_LOG_OOM, "slurm-ssh")

    assert result.cause_class == RunJobCauseClass.RESOURCE_KILL
    assert result.cause


@pytest.mark.parametrize("kind", ["local", None])
def test_the_same_oom_log_is_not_a_kill_on_other_kinds(kind: str | None) -> None:
    assert _classify(evidence.RULE_LOG_OOM, kind).cause_class != (
        RunJobCauseClass.RESOURCE_KILL
    )


@pytest.mark.parametrize("kind", ["local", "slurm-ssh", None])
def test_generic_patterns_apply_to_every_kind(kind: str | None) -> None:
    solver = _classify(evidence.RULE_LOG_SOLVER_INFEASIBLE, kind)
    transient = _classify(evidence.SCHEDULER_LOG_ZENODO_504, kind)

    assert solver.cause_class == RunJobCauseClass.SOLVER
    assert transient.cause_class == RunJobCauseClass.EXTERNAL_TRANSIENT


def test_a_gap_of_200_characters_still_names_the_class() -> None:
    gap = "x" * 200

    solver = _classify(f"solver {gap} not found", None)
    kill = _classify(f"cancelled at {gap} due to", "slurm-ssh")

    assert solver.cause_class == RunJobCauseClass.SOLVER
    assert kill.cause_class == RunJobCauseClass.RESOURCE_KILL


@pytest.mark.parametrize(
    ("pattern", "word"),
    [(_SOLVER, "solver "), (_KILL, "cancelled at ")],
    ids=["solver", "kill"],
)
def test_a_repeated_word_is_searched_in_linear_time(
    pattern: re.Pattern[str], word: str
) -> None:
    # Five times the event limit, as one event costs a quadratic pattern only 10 ms.
    line = word * (5 * EVENT_TEXT_MAX // len(word))
    assert pattern.search(line) is None
    assert best_cpu_ms(lambda: pattern.search(line)) < 50


def test_a_job_full_of_kill_words_is_classified_in_linear_time() -> None:
    line = "cancelled at " * (EVENT_TEXT_MAX // 13)

    def run():
        return classify(
            exception=None,
            traceback=line,
            tails=[line] * 8,
            verdict=None,
            kind="slurm-ssh",
        )

    assert run().cause_class == RunJobCauseClass.UNKNOWN
    assert best_cpu_ms(run) < 50


def test_the_scheduler_verdict_only_counts_for_the_slurm_kind() -> None:
    verdict = SchedulerVerdict(job_id="7", state="TIMEOUT", exit_code=None, reason=None)

    def run(kind: str | None):
        return classify(
            exception=None, traceback=None, tails=[], verdict=verdict, kind=kind
        )

    assert run("slurm-ssh").cause == "Slurm job 7 ended TIMEOUT"
    assert run("slurm-ssh").cause_class == RunJobCauseClass.RESOURCE_KILL
    assert run("local").cause is None
    assert run("local").cause_class == RunJobCauseClass.UNKNOWN


def _hub_tail(workdir: Path, path: str) -> str | None:
    return asyncio.run(HubMirror().read_workdir_tail(str(workdir), path, 100))


def test_a_fifo_as_job_log_reads_as_none_at_once(tmp_path: Path) -> None:
    os.mkfifo(tmp_path / "a.log")

    read = lambda: _hub_tail(tmp_path, "a.log")  # noqa: E731

    assert call_without_blocking(tmp_path / "a.log", read) is None


def test_a_job_log_swapped_for_a_link_reads_as_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workdir = tmp_path / "project"
    workdir.mkdir()
    (workdir / "a.log").write_text("ordinary")
    (tmp_path / "secret").write_text("SECRET")
    swap_on_open(monkeypatch, workdir.resolve() / "a.log", tmp_path / "secret")

    assert _hub_tail(workdir, "a.log") is None
    assert (workdir / "a.log").is_symlink()


@pytest.mark.parametrize(
    ("target", "expected"), [("project/real", "inside"), ("elsewhere", None)]
)
def test_a_linked_log_folder_is_read_only_inside_the_project(
    tmp_path: Path, target: str, expected: str | None
) -> None:
    workdir = tmp_path / "project"
    workdir.mkdir()
    (tmp_path / target).mkdir()
    (tmp_path / target / "a.log").write_text("inside")
    (workdir / "logs").symlink_to(tmp_path / target)

    assert _hub_tail(workdir, "logs/a.log") == expected
