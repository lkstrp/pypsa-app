"""The failed-jobs summary a failed run's monitor event and status carry.

Driven with transient ORM rows: a registered project (``path`` set) is its
own workdir, so the log fallback reads straight from ``tmp_path``.
"""

from __future__ import annotations

import os
from datetime import datetime
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.models import (
    Project,
    Run,
    RunJob,
    RunJobCauseClass,
    RunJobStatus,
)
from pypsa_app.backend.services.runs.failures import (
    failed_jobs_block,
    failure_line,
    innermost_frame,
    status_failed_jobs,
)
from tests.support.fifo import call_without_blocking
from tests.support.folder_swap import swap_on_open

if TYPE_CHECKING:
    from pathlib import Path

_TRACEBACK = (
    "Traceback (most recent call last):\n"
    '  File "/env/snakemake/executors/local.py", line 420, in run\n'
    "    self.cache.fetch(job)\n"
    '  File "/env/snakemake/caching/local.py", line 118, in fetch\n'
    "    os.symlink(cachefile, outputfile)\n"
    "FileExistsError: [Errno 17] File exists: 'base.nc'"
)
_EXCEPTION = "FileExistsError: [Errno 17] File exists: 'base.nc'"


def _job(
    jobid: int,
    rule: str = "base_network",
    *,
    traceback: str | None = _TRACEBACK,
    wildcards: dict | None = None,
    log_path: str | None = None,
    minute: int = 0,
    cause: str | None = None,
    cause_class: RunJobCauseClass | None = None,
) -> RunJob:
    return RunJob(
        snakemake_job_id=jobid,
        rule=rule,
        status=RunJobStatus.FAILED,
        traceback=traceback,
        wildcards=wildcards,
        log_path=log_path,
        cause=cause,
        cause_class=cause_class,
        finished_at=datetime(2025, 1, 1, 10, minute),  # noqa: DTZ001
    )


def _project(tmp_path: Path) -> Project:
    return Project(name="p", path=str(tmp_path))


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param(
            _TRACEBACK, "/env/snakemake/caching/local.py:118", id="last-frame-wins"
        ),
        pytest.param(
            'WorkflowError in file "/w/Snakefile", line 3:\nbad config',
            "/w/Snakefile:3",
            id="format-error-header-without-frames",
        ),
        pytest.param("ValueError: bad", None, id="no-frame"),
    ],
)
def test_innermost_frame(text: str, expected: str | None) -> None:
    assert innermost_frame(text) == expected


class TestFailureLine:
    @pytest.mark.parametrize(
        ("traceback", "expected"),
        [
            (
                (
                    "RuleException:\n"
                    'CalledProcessError in file "/w/Snakefile", line 12:\n'
                    "Command 'false'\n"
                    "        echo done' returned non-zero exit status 1."
                ),
                "CalledProcessError: Command 'false'",
            ),
            (
                (
                    'ValueError in rule solve in file "/w/Snakefile", line 7:\n'
                    "bad value\n"
                    '  File "/w/Snakefile", line 7, in <module>'
                ),
                "ValueError: bad value",
            ),
            (
                'WorkflowError:\n  File "/w/Snakefile", line 3, in <module>',
                "WorkflowError",
            ),
            ('WorkflowError in file "/w/Snakefile", line 3.', "WorkflowError"),
            (
                "Cancelling snakemake on user request.",
                "Cancelling snakemake on user request.",
            ),
            (_TRACEBACK, _EXCEPTION),
            ("  \n\n", None),
        ],
    )
    def test_line_for_each_format_error_shape(
        self, traceback: str, expected: str | None
    ) -> None:
        assert failure_line(_job(1, traceback=traceback)) == expected

    def test_a_traceback_of_wrapper_headers_still_gives_a_line(self) -> None:
        assert failure_line(_job(1, traceback="A:\n" * 5461)) == "A"


def _enriched(cause: str) -> str:
    return (
        "== tail of logs/a.log (last 4096 bytes) ==\nsome output\n"
        f"== tail of logs/b.log (last 4096 bytes) ==\n{cause}"
    )


class TestFailedJobsBlock:
    def test_one_line_per_job_with_wildcards_and_frame(self, tmp_path: Path) -> None:
        block = failed_jobs_block(
            _project(tmp_path),
            [_job(4, "solve", wildcards={"clusters": 37, "opts": "3H"})],
        )
        assert block == (
            "Failed jobs:\n"
            f"- solve[clusters=37,opts=3H] (jobid 4): {_EXCEPTION}"
            " @ /env/snakemake/caching/local.py:118"
        )

    def test_frame_omitted_when_none_parses(self, tmp_path: Path) -> None:
        block = failed_jobs_block(
            _project(tmp_path), [_job(4, traceback="ValueError: bad")]
        )
        assert block == "Failed jobs:\n- base_network (jobid 4): ValueError: bad"

    def test_identical_exceptions_group_into_one_line(self, tmp_path: Path) -> None:
        jobs = [_job(1, "rule_a"), _job(2, "rule_b"), _job(3, "rule_c")]
        block = failed_jobs_block(_project(tmp_path), jobs)
        assert block is not None
        lines = block.splitlines()
        assert len(lines) == 2
        assert lines[1].startswith(f"- rule_a (jobid 1): {_EXCEPTION}")
        assert lines[1].endswith("(3 jobs: rule_a, rule_b, rule_c)")

    def test_enriched_rows_sharing_a_cause_group(self, tmp_path: Path) -> None:
        cause = "slurmstepd: error: Detected 1 oom_kill event"
        jobs = [
            _job(1, "rule_a", traceback=_enriched(cause), cause=cause),
            _job(2, "rule_b", traceback=_enriched(cause), cause=cause),
        ]
        block = failed_jobs_block(_project(tmp_path), jobs)
        assert block == (
            f"Failed jobs:\n- rule_a (jobid 1): {cause} (2 jobs: rule_a, rule_b)"
        )

    def test_enriched_row_shows_cause_not_header(self, tmp_path: Path) -> None:
        block = failed_jobs_block(
            _project(tmp_path),
            [
                _job(
                    1,
                    traceback=_enriched(
                        "Traceback (most recent call last):\nValueError: bad input"
                    ),
                )
            ],
        )
        assert block is not None
        assert "ValueError: bad input" in block
        assert "== tail of" not in block

    def test_enriched_row_without_cause_shows_stored_evidence(
        self, tmp_path: Path
    ) -> None:
        block = failed_jobs_block(
            _project(tmp_path), [_job(1, traceback=_enriched("all fine"))]
        )
        assert block == (
            "Failed jobs:\n- base_network (jobid 1): no exception captured\n"
            "  stored evidence:\n"
            "    == tail of logs/a.log (last 4096 bytes) ==\n"
            "    some output\n"
            "    == tail of logs/b.log (last 4096 bytes) ==\n"
            "    all fine"
        )

    def test_caps_at_five_lines_then_counts_the_rest(self, tmp_path: Path) -> None:
        jobs = [
            _job(n, f"rule_{n}", traceback=f"Traceback\nValueError: {n}")
            for n in range(8)
        ]
        block = failed_jobs_block(_project(tmp_path), jobs)
        assert block is not None
        lines = block.splitlines()
        assert len(lines) == 1 + 5 + 1
        assert lines[-1] == "+3 more failed jobs"

    def test_job_without_exception_shows_its_log_tail(self, tmp_path: Path) -> None:
        log = tmp_path / "logs" / "solve.log"
        log.parent.mkdir()
        log.write_text("".join(f"line {n}\n" for n in range(30)) + "exit 1: solver\n")
        block = failed_jobs_block(
            _project(tmp_path),
            [_job(4, "solve", traceback=None, log_path="logs/solve.log")],
        )
        assert block is not None
        assert "- solve (jobid 4): no exception captured" in block
        assert "tail of logs/solve.log:" in block
        assert "    exit 1: solver" in block
        assert "line 20" not in block
        assert "line 21" in block

    def test_missing_log_file_is_skipped(self, tmp_path: Path) -> None:
        block = failed_jobs_block(
            _project(tmp_path),
            [_job(4, "solve", traceback=None, log_path="logs/gone.log")],
        )
        assert block == "Failed jobs:\n- solve (jobid 4): no exception captured"

    def test_no_jobs_renders_nothing(self, tmp_path: Path) -> None:
        assert failed_jobs_block(_project(tmp_path), []) is None


class TestStatusFailedJobs:
    def test_every_failed_job_earliest_first(self) -> None:
        run = Run(
            jobs=[
                _job(2, "late", minute=5, log_path="logs/late.log"),
                _job(1, "early", minute=1),
                RunJob(snakemake_job_id=3, rule="ok", status=RunJobStatus.COMPLETED),
            ]
        )
        failures = status_failed_jobs(run)
        assert [f.snakemake_job_id for f in failures] == [1, 2]
        assert failures[0].traceback == _TRACEBACK
        assert failures[1].log_path == "logs/late.log"

    def test_caps_count_and_traceback_size(self) -> None:
        huge = "x" * 30_000 + "\nValueError: end"
        run = Run(jobs=[_job(n, traceback=huge) for n in range(30)])
        failures = status_failed_jobs(run)
        assert len(failures) == 20
        assert all(len(f.traceback or "") == 24000 for f in failures)
        assert failures[0].traceback is not None
        assert failures[0].traceback.endswith("ValueError: end")

    @pytest.mark.parametrize(
        "text",
        [
            pytest.param(
                "Traceback (most recent call last):\n" + "t" * 17_500,
                id="leading-python-traceback",
            ),
            pytest.param(
                "".join(
                    f"== tail of logs/{n}.log (last 4096 bytes) ==\n"
                    + "y" * 4000
                    + "\n"
                    for n in range(3)
                ),
                id="12-kib-enriched",
            ),
        ],
    )
    def test_keeps_a_full_evidence_traceback_intact(self, text: str) -> None:
        run = Run(jobs=[_job(1, traceback=text)])
        (failure,) = status_failed_jobs(run)
        assert failure.traceback == text


class TestCauseClass:
    def test_cause_and_class_render_in_brackets(self, tmp_path: Path) -> None:
        job = _job(
            1,
            "rule",
            traceback=None,
            cause="WorkflowError: HTTP 504",
            cause_class=RunJobCauseClass.EXTERNAL_TRANSIENT,
        )
        block = failed_jobs_block(_project(tmp_path), [job])
        assert block is not None
        assert "- rule (jobid 1) [external-transient]: WorkflowError: HTTP 504" in block

    def test_unknown_renders_without_bracket(self, tmp_path: Path) -> None:
        job = _job(
            1,
            "rule",
            traceback=None,
            cause="boom",
            cause_class=RunJobCauseClass.UNKNOWN,
        )
        block = failed_jobs_block(_project(tmp_path), [job])
        assert block == "Failed jobs:\n- rule (jobid 1): boom"

    def test_jobs_sharing_a_cause_group(self, tmp_path: Path) -> None:
        jobs = [
            _job(
                i,
                f"r{i}",
                traceback=None,
                cause="same",
                cause_class=RunJobCauseClass.SOLVER,
            )
            for i in (1, 2)
        ]
        block = failed_jobs_block(_project(tmp_path), jobs)
        assert block is not None
        assert block.count("\n- ") == 1
        assert "[solver]: same" in block
        assert "(2 jobs: r1, r2)" in block

    def test_stored_evidence_without_a_hub_file(self, tmp_path: Path) -> None:
        sections = "== tail of logs/a.log (last 4096 bytes) ==\nline one\nline two\n"
        job = _job(1, "rule", traceback=sections, log_path="logs/missing.log")
        block = failed_jobs_block(_project(tmp_path), [job])
        assert block is not None
        assert "no exception captured" in block
        assert "stored evidence:" in block
        assert "    line two" in block
        assert "tail of logs/missing.log" not in block

    def test_status_failures_carry_the_new_fields(self) -> None:
        job = _job(
            1,
            cause="c",
            cause_class=RunJobCauseClass.RESOURCE_KILL,
        )
        job.scheduler_job_id = "77"
        run = Run(jobs=[job])
        (failure,) = status_failed_jobs(run)
        assert failure.scheduler_job_id == "77"
        assert failure.cause_class == RunJobCauseClass.RESOURCE_KILL
        assert failure.cause == "c"


def test_block_cuts_a_long_wildcard_label_but_keeps_the_jobid(tmp_path: Path) -> None:
    job = _job(7, rule="solve", wildcards={"opts": "x" * 5000})
    block = failed_jobs_block(_project(tmp_path), [job])
    label = "solve[opts=" + "x" * 188 + "…"
    assert f"- {label} (jobid 7): " in block


def test_block_cuts_a_long_exception_line_and_frame(tmp_path: Path) -> None:
    traceback = (
        "Traceback (most recent call last):\n"
        f'  File "/{"d" * 300}.py", line 3, in run\n'
        f"ValueError: {'x' * 300}"
    )
    block = failed_jobs_block(_project(tmp_path), [_job(1, traceback=traceback)])
    line = "ValueError: " + "x" * 187 + "…"
    frame = "/" + "d" * 198 + "…:3"
    assert block == f"Failed jobs:\n- base_network (jobid 1): {line} @ {frame}"


def test_block_groups_by_the_full_line_not_the_cut_one(tmp_path: Path) -> None:
    jobs = [
        _job(1, cause="x" * 300 + "a"),
        _job(2, cause="x" * 300 + "b"),
    ]
    block = failed_jobs_block(_project(tmp_path), jobs)
    assert block.count("\n- ") == 2
    assert failure_line(jobs[0]) == "x" * 300 + "a"


def test_block_cuts_the_log_path_of_a_tail(tmp_path: Path) -> None:
    log_path = "/".join(["d" * 100] * 3) + "/job.log"
    (tmp_path / log_path).parent.mkdir(parents=True)
    (tmp_path / log_path).write_text("boom\n")
    job = _job(1, traceback=None, log_path=log_path)
    block = failed_jobs_block(_project(tmp_path), [job])
    shown = "d" * 100 + "/" + "d" * 98 + "…"
    assert f"\n  tail of {shown}:\n    boom" in block


def test_block_lists_ten_grouped_rules_and_counts_the_rest(tmp_path: Path) -> None:
    jobs = [_job(i, rule=f"rule_{i}") for i in range(12)]
    block = failed_jobs_block(_project(tmp_path), jobs)
    listed = ", ".join(f"rule_{i}" for i in range(10))
    assert block.endswith(f" (12 jobs: {listed} +2 more)")


def test_block_cuts_each_grouped_rule_name(tmp_path: Path) -> None:
    jobs = [_job(1, rule="a" * 300), _job(2, rule="b" * 300)]
    block = failed_jobs_block(_project(tmp_path), jobs)
    assert block.endswith(f" (2 jobs: {'a' * 199}…, {'b' * 199}…)")


def _logged_block(tmp_path: Path) -> str | None:
    job = _job(4, "solve", traceback=None, log_path="solve.log")
    return failed_jobs_block(_project(tmp_path), [job])


def test_a_fifo_as_job_log_gives_no_tail_at_once(tmp_path: Path) -> None:
    os.mkfifo(tmp_path / "solve.log")

    block = call_without_blocking(
        tmp_path / "solve.log", lambda: _logged_block(tmp_path)
    )

    assert "no exception captured" in block
    assert "tail of" not in block


def test_a_job_log_swapped_for_a_link_gives_no_tail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workdir = tmp_path / "project"
    workdir.mkdir()
    (workdir / "solve.log").write_text("ordinary\n")
    outside = tmp_path / "secret"
    outside.write_text("SECRET\n")
    swap_on_open(monkeypatch, workdir.resolve() / "solve.log", outside)

    block = _logged_block(workdir)

    assert (workdir / "solve.log").is_symlink()
    assert "SECRET" not in block
