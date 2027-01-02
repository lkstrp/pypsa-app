"""Unit tests for ``services/runs/record.py``'s event projection.

``apply_events`` is exercised directly with typed events (the dataclasses
``runner._events.parse_events`` returns) and a plain DB session, with no backend
involved.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, get_args

import pytest

from pypsa_app.backend.graph.diagnosis import DiagnosisReport
from pypsa_app.backend.models import (
    ComputeBackendRow,
    Project,
    Run,
    RunJob,
    RunJobCache,
    RunJobCauseClass,
    RunJobStatus,
    RunStatus,
)
from pypsa_app.backend.services.runs.evidence import TAIL_HEADER, VERDICT_HEADER
from pypsa_app.backend.services.runs.failures import failed_jobs_block
from pypsa_app.backend.services.runs.record import (
    _EventProjector,
    _is_retry,
    apply_events,
    earliest_failed_job,
    failed_jobs_of,
    job_rows,
    rule_aggregates,
    upstream_edges,
)
from pypsa_app.backend.services.study.settle import settle_study_run
from runner._events import (
    JobError,
    Rulegraph,
    RunEvent,
    Section,
    WorkflowStarted,
    parse_events,
)
from runner.plugin.snakemake_logger_plugin_pypsa_app import (
    EVENT_NAMES,
    LogHandler,
    LogHandlerSettings,
)
from tests.support import evidence
from tests.support.events import (
    TS,
    benchmark,
    cap_job_rows,
    error,
    job_finished,
    job_info,
    job_started,
    progress,
    workflow_started,
)
from tests.support.memory import memory_limit
from tests.support.study import failed_run_with_job
from tests.support.waiting import fs_clock_past

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

T1 = TS + timedelta(minutes=1)
T5 = TS + timedelta(minutes=5)
T6 = TS + timedelta(minutes=6)


def _run(db: Session, kind: str | None = "slurm-ssh", **kwargs: object) -> Run:
    project = Project(name="p")
    db.add(project)
    db.flush()
    if kind is not None:
        backend = ComputeBackendRow(name=f"b-{uuid.uuid4().hex[:6]}", type=kind)
        db.add(backend)
        db.flush()
        kwargs["backend_id"] = backend.id
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="pypsa-eur",
        status=RunStatus.RUNNING,
        **kwargs,
    )
    db.add(run)
    db.commit()
    return run


@pytest.fixture
def run(db: Session) -> Run:
    return _run(db)


def _reload(db: Session, run: Run) -> Run:
    """A fresh ORM instance for the same row, so relationship caches don't
    hide whether a write actually reached the database."""
    db.expire_all()
    return db.get(Run, run.id)


def _job_error(jobid: int, message: str = "Error in rule solve:", **fields) -> JobError:
    defaults = {
        "ts": TS,
        "exception": None,
        "traceback": None,
        "log": [],
        "external_jobid": None,
        "sections": [],
        "sacct": None,
    }
    return JobError(jobid=jobid, message=message, **{**defaults, **fields})


class TestApplyEventsHappyPath:
    def test_full_sequence_yields_completed_rows_with_metadata_and_progress(
        self, db: Session, run: Run
    ) -> None:
        local = TS.astimezone(timezone(timedelta(hours=2)))
        events = [
            Rulegraph(ts=TS, rulegraph={"nodes": ["a"]}),
            job_info(
                1,
                wildcards={"sample": "A"},
                resources={"mem_mb": 2000},
                threads=4,
                shellcmd="echo hi",
                log=["logs/1.log"],
                input=["a.txt"],
                output=["b.txt", "c.txt"],
            ),
            job_started(1, ts=local),
            job_finished(1, ts=T5),
            progress(1, 1),
        ]
        apply_events(db, run, events)
        db.commit()

        run = _reload(db, run)
        assert run.jobs_finished == 1
        assert run.total_job_count == 1
        assert run.rulegraph == {"nodes": ["a"]}
        (job,) = run.jobs
        assert job.rule == "solve"
        assert job.wildcards == {"sample": "A"}
        assert job.resources == {"mem_mb": 2000}
        assert job.threads == 4
        assert job.shellcmd == "echo hi"
        assert job.log_path == "logs/1.log"
        assert job.inputs == ["a.txt"]
        assert job.outputs == ["b.txt", "c.txt"]
        assert job.status == RunJobStatus.COMPLETED
        assert job.started_at.isoformat() == "2025-01-01T10:00:00"
        assert job.finished_at.isoformat() == "2025-01-01T10:05:00"
        assert job.wall_seconds == 300.0


class TestEventNameParity:
    def test_apply_dispatches_every_event_type_to_its_handler(
        self, db: Session, run: Run
    ) -> None:
        projector = _EventProjector(db, run)
        handled: list[str] = []
        names = {
            cls.__dataclass_fields__["event"].default: cls
            for cls in get_args(RunEvent)
            if cls is not WorkflowStarted
        }
        for name in names:
            setattr(projector, f"_apply_{name}", lambda _e, n=name: handled.append(n))
        # The match arms test class identity only, so field-less instances route.
        projector.apply([object.__new__(cls) for cls in names.values()])
        assert handled == list(names)
        assert set(names) == EVENT_NAMES - {"workflow_started"}


def test_a_wrong_schema_header_applies_nothing_after_it(db: Session, run: Run) -> None:
    events = [progress(1, 2), workflow_started(1), progress(2, 2), job_info(1)]

    applied = apply_events(db, run, events)
    db.commit()

    assert applied.schema_mismatch == 1
    run = _reload(db, run)
    assert run.jobs_finished == 1
    assert run.jobs == []


class TestTelemetryLimits:
    @pytest.fixture(autouse=True)
    def _cap(self, monkeypatch: pytest.MonkeyPatch) -> None:
        cap_job_rows(monkeypatch, 2)

    def test_a_run_at_the_cap_drops_nothing(self, db: Session, run: Run) -> None:
        applied = apply_events(db, run, [job_info(1), job_started(1, 2)])
        db.commit()

        assert applied.jobs_capped is False
        run = _reload(db, run)
        assert len(run.jobs) == 2
        assert run.telemetry_dropped == 0

    def test_job_ids_past_the_cap_create_no_rows(self, db: Session, run: Run) -> None:
        events = [
            job_info(1),
            job_info(2),
            job_info(3),
            job_started(4, 5, 6),
            job_finished(3),
            benchmark(3, s=1.0),
            _job_error(3),
        ]
        applied = apply_events(db, run, events)
        db.commit()

        assert applied.jobs_capped is True
        assert applied.failures == []
        run = _reload(db, run)
        assert [job.snakemake_job_id for job in run.jobs] == [1, 2]
        assert run.telemetry_dropped == 5

    def test_known_jobs_still_apply_past_the_cap(self, db: Session, run: Run) -> None:
        apply_events(db, run, [job_info(1), job_info(2)])
        db.commit()

        applied = apply_events(db, run, [job_started(3, 1, 2), job_finished(1, ts=T5)])
        db.commit()

        assert applied.jobs_capped is True
        run = _reload(db, run)
        assert [(job.snakemake_job_id, job.status) for job in run.jobs] == [
            (1, RunJobStatus.COMPLETED),
            (2, RunJobStatus.RUNNING),
        ]
        assert run.telemetry_dropped == 1

    def test_the_count_adds_up_and_a_replay_replaces_it(
        self, db: Session, run: Run
    ) -> None:
        first = [job_info(1), job_info(2), job_info(3)]

        def drain(events: list[RunEvent], dropped: int, *, from_start: bool) -> int:
            apply_events(db, run, events, dropped=dropped, from_start=from_start)
            db.commit()
            return _reload(db, run).telemetry_dropped

        assert drain(first, 2, from_start=True) == 3
        assert drain([job_info(4)], 1, from_start=False) == 5
        assert drain(first, 2, from_start=True) == 3

    def test_a_schema_mismatch_still_records_the_count(
        self, db: Session, run: Run
    ) -> None:
        apply_events(db, run, [workflow_started(1)], dropped=2)
        db.commit()

        assert _reload(db, run).telemetry_dropped == 2


_TRACEBACK = (
    "Traceback (most recent call last):\n"
    '  File "/env/snakemake/caching/local.py", line 118, in fetch\n'
    "FileExistsError: [Errno 17] File exists: 'base.nc'"
)
_EXCEPTION_LINE = "FileExistsError: [Errno 17] File exists: 'base.nc'"


def _paired_job_error(jobid: int, ts=T5) -> JobError:
    """A `job_error` the plugin paired with the `error` preceding it."""
    return _job_error(jobid, exception=_EXCEPTION_LINE, traceback=_TRACEBACK, ts=ts)


class TestApplyEventsErrorAttachment:
    def test_error_event_attaches_nothing_to_failed_jobs(
        self, db: Session, run: Run
    ) -> None:
        events = [
            job_info(1),
            job_info(2, rule="prepare"),
            _job_error(1, "boom-1"),
            _job_error(2, "boom-2"),
            error(_TRACEBACK, exception=_EXCEPTION_LINE),
        ]
        apply_events(db, run, events)
        db.commit()

        run = _reload(db, run)
        assert run.error == _EXCEPTION_LINE
        assert [(job.error_message, job.traceback) for job in run.jobs] == [
            ("boom-1", None),
            ("boom-2", None),
        ]

    def test_first_error_wins_across_events_and_drains(
        self, db: Session, run: Run
    ) -> None:
        apply_events(db, run, [error("", exception="WorkflowError")])
        db.commit()
        apply_events(db, run, [error("later", exception="ValueError: later")])
        db.commit()

        run = _reload(db, run)
        assert run.error == "WorkflowError"
        assert run.jobs == []


class TestFailedJobLogs:
    def test_failures_list_the_log_paths_of_each_job(
        self, db: Session, run: Run
    ) -> None:
        applied = apply_events(
            db,
            run,
            [
                job_info(1),
                _job_error(1, log=["logs/a.log", "logs/a.log", "slurm/out.log"]),
                job_info(2, log=["logs/x.log"]),
                _job_error(2),
                _job_error(3, log=["a.log"]),
                _job_error(3, log=["b.log"]),
                _job_error(4, traceback="Traceback ...", log=["logs/a.log"]),
            ],
        )
        db.commit()

        assert [(f.job.snakemake_job_id, f.log_paths) for f in applied.failures] == [
            (1, ["logs/a.log", "slurm/out.log"]),
            (2, ["logs/x.log"]),
            (3, ["b.log"]),
        ]
        assert all(f.job.cause_class is None for f in applied.failures)


class TestFailedJobsOf:
    def test_orders_by_finish_then_job_id_and_matches_earliest_failed_job(
        self, db: Session, run: Run
    ) -> None:
        events = [job_info(jobid) for jobid in (5, 1, 2, 3, 4)] + [
            _paired_job_error(3, ts=T6),
            _paired_job_error(5, ts=T5),
            _paired_job_error(2, ts=T5),
            _paired_job_error(1, ts=T6),
            job_finished(4, ts=T1),
        ]
        apply_events(db, run, events)
        db.commit()

        run = _reload(db, run)
        failed = failed_jobs_of(run)
        assert [job.snakemake_job_id for job in failed] == [2, 5, 1, 3]
        assert failed[0] is earliest_failed_job(db, run.id)


class TestApplyEventsJobStartedRacesJobInfo:
    def test_job_started_before_job_info_creates_placeholder_later_filled(
        self, db: Session, run: Run
    ) -> None:
        events = [job_started(7), job_info(7, threads=2)]
        apply_events(db, run, events)
        db.commit()

        (job,) = job_rows(db, run.id)
        assert job.rule == "solve"
        assert job.threads == 2
        assert job.status == RunJobStatus.RUNNING
        assert job.started_at is not None


class TestApplyEventsRetry:
    """Snakemake retries a failed job under the same job id: `job_error`,
    then `job_started` and `job_finished` (or another `job_error`)."""

    def test_unretried_failure_without_evidence_is_listed(
        self, db: Session, run: Run
    ) -> None:
        applied = apply_events(
            db,
            run,
            [
                job_info(1),
                job_started(1),
                _job_error(
                    1, exception="ValueError: boom", log=["a.log"], external_jobid="42"
                ),
            ],
        )
        db.commit()

        (job,) = job_rows(db, run.id)
        assert job.status == RunJobStatus.FAILED
        assert job.error_message == "ValueError: boom\nError in rule solve:"
        assert job.cause == "ValueError: boom"
        assert job.cause_class == RunJobCauseClass.UNKNOWN
        assert job.finished_at is not None
        assert job.scheduler_job_id == "42"
        assert [(f.job.snakemake_job_id, f.log_paths) for f in applied.failures] == [
            (1, ["a.log"])
        ]

    def test_replayed_completed_job_keeps_benchmark_and_cache(
        self, db: Session, run: Run
    ) -> None:
        apply_events(
            db,
            run,
            [
                job_info(1),
                job_started(1, ts=TS),
                job_finished(1, cache="hit", ts=T5),
                benchmark(1, s=12.5),
            ],
        )
        db.commit()

        apply_events(
            db, run, [job_started(1, ts=TS), job_finished(1, cache="hit", ts=T5)]
        )
        db.commit()

        (job,) = job_rows(db, run.id)
        assert job.status == RunJobStatus.COMPLETED
        assert job.wall_seconds == 12.5
        assert job.cache == RunJobCache.HIT
        assert job.started_at == TS.replace(tzinfo=None)
        assert job.finished_at == T5.replace(tzinfo=None)

    @staticmethod
    def _retry_success() -> list[RunEvent]:
        return [
            job_info(1),
            job_started(1, ts=TS),
            _job_error(
                1,
                exception="ValueError: boom",
                log=["a.log"],
                external_jobid="42",
                ts=T1,
            ),
            job_started(1, ts=T5),
            job_finished(1, ts=T6),
        ]

    @staticmethod
    def _assert_clean_success(job: RunJob) -> None:
        assert job.status == RunJobStatus.COMPLETED
        assert job.error_message is None
        assert job.traceback is None
        assert job.cause is None
        assert job.cause_class is None
        assert job.scheduler_job_id is None
        assert job.started_at == T5.replace(tzinfo=None)
        assert job.finished_at == T6.replace(tzinfo=None)
        assert job.wall_seconds == 60

    @pytest.mark.parametrize("mode", ["one-batch", "enriched"])
    def test_successful_retry_is_clean(self, db: Session, run: Run, mode: str) -> None:
        events = self._retry_success()
        if mode == "one-batch":
            batches = [events]
        else:
            batches = [events[:3], events[3:]]
        results = []
        for batch in batches:
            results.append(apply_events(db, run, batch))
            db.commit()
            if mode == "enriched" and len(results) == 1:
                assert [f.job.snakemake_job_id for f in results[0].failures] == [1]
                job = _reload(db, run).jobs[0]
                job.traceback = f"{TAIL_HEADER}a.log (last 4 of 4 bytes) ==\nboom"
                job.error_message = f"ValueError: boom\n{job.error_message}"
                db.commit()

        (job,) = job_rows(db, run.id)
        self._assert_clean_success(job)
        assert results[-1].failures == []

    @staticmethod
    def _error_then_finish() -> list[RunEvent]:
        """An error and then a finish with no retry start in between."""
        return [
            job_info(1),
            job_started(1, ts=TS),
            _job_error(
                1,
                exception="ValueError: boom",
                log=["a.log"],
                external_jobid="42",
                ts=T1,
            ),
            job_finished(1, ts=T6),
        ]

    @staticmethod
    def _assert_clean_finish(job: RunJob) -> None:
        assert job.status == RunJobStatus.COMPLETED
        assert job.error_message is None
        assert job.traceback is None
        assert job.cause is None
        assert job.cause_class is None
        assert job.scheduler_job_id is None
        assert job.finished_at == T6.replace(tzinfo=None)

    def test_a_finish_after_an_error_is_clean_in_every_batch_split(
        self, db: Session
    ) -> None:
        events = self._error_then_finish()
        tail = events[2:]
        for name, batches, listed in [
            ("one batch", [events], []),
            ("split", [events[:3], events[3:]], [1]),
            ("replayed", [events, tail], []),
            ("replayed split", [events, tail[:1], tail[1:]], []),
        ]:
            run = _run(db)
            results = []
            for batch in batches:
                results.append(apply_events(db, run, batch))
                db.commit()

            (job,) = job_rows(db, run.id)
            self._assert_clean_finish(job)
            first = [f.job.snakemake_job_id for f in results[0].failures]
            assert first == listed, name
            assert results[-1].failures == [], name

    def test_failed_retry_keeps_only_the_last_attempt_of_each_job(
        self, db: Session, run: Run
    ) -> None:
        second = {1: "42", 2: None}
        events = [
            event
            for jobid, external_jobid in second.items()
            for event in (
                job_info(jobid),
                job_started(jobid, ts=TS),
                _job_error(
                    jobid,
                    exception="ValueError: boom",
                    log=["a.log"],
                    external_jobid="41",
                    ts=T1,
                ),
                job_started(jobid, ts=T5),
                _job_error(
                    jobid,
                    "Error in rule solve: second",
                    log=["b.log"],
                    external_jobid=external_jobid,
                    ts=T6,
                ),
            )
        ]
        applied = apply_events(db, run, events)
        db.commit()

        jobs = job_rows(db, run.id)
        assert {job.snakemake_job_id: job.scheduler_job_id for job in jobs} == second
        for job in jobs:
            assert job.status == RunJobStatus.FAILED
            assert job.error_message == "Error in rule solve: second"
            assert job.finished_at == T6.replace(tzinfo=None)
            assert job.cause is None
            assert job.cause_class is None
        assert [(f.job.snakemake_job_id, f.log_paths) for f in applied.failures] == [
            (1, ["b.log"]),
            (2, ["b.log"]),
        ]

    def test_failed_retry_with_evidence_keeps_only_its_evidence(
        self, db: Session, run: Run
    ) -> None:
        retry_error = dataclasses.replace(
            evidence.job_error_event(
                1, external_jobid="5346061", sections=[], sacct=evidence.SACCT_OOM
            ),
            ts=T6,
        )
        applied = apply_events(
            db,
            run,
            [
                job_info(1),
                job_started(1, ts=TS),
                _job_error(1, exception="ValueError: boom", log=["a.log"], ts=T1),
                job_started(1, ts=T5),
                retry_error,
            ],
        )
        db.commit()

        (job,) = job_rows(db, run.id)
        assert job.status == RunJobStatus.FAILED
        assert job.cause_class == RunJobCauseClass.RESOURCE_KILL
        assert "OUT_OF_MEMORY" in job.traceback
        assert "ValueError" not in job.error_message
        assert applied.failures == []

    def test_full_replay_of_a_successful_retry_leaves_the_row_unchanged(
        self, db: Session, run: Run
    ) -> None:
        events = self._retry_success()
        apply_events(db, run, events)
        db.commit()

        def snapshot() -> tuple:
            (job,) = job_rows(db, run.id)
            return (
                job.id,
                job.status,
                job.error_message,
                job.traceback,
                job.cause,
                job.cause_class,
                job.started_at,
                job.finished_at,
                job.wall_seconds,
                job.scheduler_job_id,
            )

        before = snapshot()
        replayed = apply_events(db, run, events)
        db.commit()
        db.expire_all()

        assert snapshot() == before
        assert replayed.failures == []

    def test_full_replay_of_a_failed_retry_keeps_its_enrichment(
        self, db: Session, run: Run
    ) -> None:
        events = [
            job_info(1),
            job_started(1, ts=TS),
            _job_error(1, exception="ValueError: boom", log=["a.log"], ts=T1),
            job_started(1, ts=T5),
            _job_error(1, log=["b.log"], ts=T6),
        ]
        apply_events(db, run, events)
        db.commit()
        job = _reload(db, run).jobs[0]
        enriched = f"{TAIL_HEADER}b.log (last 4 of 4 bytes) ==\nboom"
        job.traceback = enriched
        job.error_message = f"ValueError: boom\n{job.error_message}"
        db.commit()

        replayed = apply_events(db, run, events)
        db.commit()

        (job,) = job_rows(db, run.id)
        assert job.status == RunJobStatus.FAILED
        assert job.traceback == enriched
        assert job.error_message == "ValueError: boom\nError in rule solve:"
        assert job.finished_at == T6.replace(tzinfo=None)
        assert replayed.failures == []

    def test_start_at_the_stored_failures_timestamp_is_not_a_retry(
        self, db: Session, run: Run
    ) -> None:
        """A start equal to the stored failure time is not after it."""
        apply_events(
            db,
            run,
            [
                job_info(1),
                job_started(1, ts=TS),
                _job_error(1, exception="ValueError: boom", external_jobid="41", ts=T1),
                job_started(1, ts=T5),
                _job_error(
                    1, "Error in rule solve: second", external_jobid="42", ts=T6
                ),
            ],
        )
        db.commit()

        apply_events(
            db,
            run,
            [
                job_started(1, ts=TS),
                _job_error(1, exception="ValueError: boom", external_jobid="41", ts=T1),
                job_started(1, ts=T6),
            ],
        )
        db.commit()

        (job,) = job_rows(db, run.id)
        assert job.finished_at == T1.replace(tzinfo=None)
        assert job.scheduler_job_id == "41"

    def test_replayed_start_before_a_newer_in_batch_failure_keeps_its_evidence(
        self, db: Session, run: Run
    ) -> None:
        """A start must also be after the row's current failure."""
        apply_events(
            db,
            run,
            [
                job_info(1),
                job_started(1, ts=TS),
                _job_error(1, exception="ValueError: boom", external_jobid="41", ts=T1),
            ],
        )
        db.commit()

        apply_events(
            db,
            run,
            [
                job_started(1, ts=T5),
                _job_error(
                    1, "Error in rule solve: second", external_jobid="42", ts=T6
                ),
                job_started(1, ts=T5),
            ],
        )
        db.commit()

        (job,) = job_rows(db, run.id)
        assert job.error_message == "Error in rule solve: second"
        assert job.finished_at == T6.replace(tzinfo=None)
        assert job.scheduler_job_id == "42"


_N0 = TS.replace(tzinfo=None)
_N1 = T1.replace(tzinfo=None)
_N5 = T5.replace(tzinfo=None)
_N6 = T6.replace(tzinfo=None)


@pytest.mark.parametrize(
    ("status", "finished_at", "stored_failure", "started", "expected"),
    [
        pytest.param(RunJobStatus.RUNNING, None, None, _N5, False, id="running"),
        pytest.param(
            RunJobStatus.FAILED, None, None, _N5, False, id="failed-no-finish-time"
        ),
        pytest.param(RunJobStatus.FAILED, _N1, _N1, _N0, False, id="replay-before"),
        pytest.param(RunJobStatus.FAILED, _N1, None, _N5, True, id="retry-after"),
        pytest.param(
            RunJobStatus.FAILED, _N1, _N6, _N6, False, id="equal-to-stored-failure"
        ),
        pytest.param(
            RunJobStatus.FAILED, _N6, _N1, _N6, False, id="equal-to-finish-time"
        ),
        pytest.param(
            RunJobStatus.FAILED, _N6, _N1, _N5, False, id="between-stored-and-newer"
        ),
        pytest.param(
            RunJobStatus.FAILED,
            _N5,
            _N1,
            _N6,
            True,
            id="after-stored-and-newer",
        ),
    ],
)
def test_is_retry(
    status: RunJobStatus,
    finished_at: datetime | None,
    stored_failure: datetime | None,
    started: datetime,
    *,
    expected: bool,
) -> None:
    assert _is_retry(status, finished_at, stored_failure, started) is expected


class TestRuleAggregates:
    def test_counts_max_sums_and_requested_memory(self, db: Session, run: Run) -> None:
        events = [
            job_info(1, resources={"mem_mb": 1000}),
            job_info(2, resources={"mem_mb": 2000}),
            job_started(1, 2),
            job_finished(1, ts=T5),
            _job_error(2, "boom"),
            benchmark(1, s=300.0, max_rss=50.0, cpu_time=20.0),
        ]
        apply_events(db, run, events)
        db.commit()

        jobs = job_rows(db, run.id)
        (aggregate,) = rule_aggregates(jobs)
        assert aggregate.rule == "solve"
        assert aggregate.jobs == 2
        assert aggregate.completed == 1
        assert aggregate.failed == 1
        assert aggregate.wall_max_seconds == 300.0
        assert aggregate.wall_total_seconds == 300.0
        assert aggregate.peak_rss_mb == 50.0
        assert aggregate.cpu_seconds == 20.0
        assert aggregate.mem_mb_requested_max == 2000
        assert aggregate.cached == 0

    def test_cached_counts_only_hit_rows(self, db: Session, run: Run) -> None:
        events = [
            job_info(1),
            job_info(2),
            job_info(3),
            job_finished(1, cache="hit"),
            job_finished(2, cache="stored"),
            job_finished(3),
        ]
        apply_events(db, run, events)
        db.commit()

        jobs = job_rows(db, run.id)
        assert [job.cache for job in jobs] == [
            RunJobCache.HIT,
            RunJobCache.STORED,
            None,
        ]
        (aggregate,) = rule_aggregates(jobs)
        assert aggregate.cached == 1


def _edge_job(
    jobid: int, inputs: list[str] | None = None, outputs: list[str] | None = None
) -> RunJob:
    return RunJob(
        snakemake_job_id=jobid,
        rule="r",
        status=RunJobStatus.COMPLETED,
        inputs=inputs,
        outputs=outputs,
    )


def upstream_ids(jobs: list[RunJob]) -> dict[int, list[int]]:
    return {
        jobid: sorted({producer for producer, _ in edges})
        for jobid, edges in upstream_edges(jobs).edges.items()
    }


class TestUpstreamIds:
    @pytest.mark.parametrize(
        ("jobs", "expected"),
        [
            pytest.param(
                [_edge_job(1, outputs=["a"]), _edge_job(2, inputs=["a"])],
                {1: [], 2: [1]},
                id="shared-path-gives-the-producer",
            ),
            pytest.param(
                [_edge_job(1, inputs=["raw"])], {1: []}, id="unproduced-input"
            ),
            pytest.param([_edge_job(1)], {1: []}, id="row-without-lists"),
        ],
    )
    def test_producer_mapping(
        self, jobs: list[RunJob], expected: dict[int, list[int]]
    ) -> None:
        assert upstream_ids(jobs) == expected

    def test_fan_in_is_sorted_deduplicated_and_skips_self(self) -> None:
        jobs = [
            _edge_job(5, inputs=["b", "a", "b", "own"], outputs=["own"]),
            _edge_job(3, outputs=["b", "a"]),
            _edge_job(1, outputs=["a"]),
        ]
        assert upstream_ids(jobs)[5] == [1, 3]

    def test_edges_join_and_report_normalized_paths(self) -> None:
        jobs = [_edge_job(1, outputs=["./x"]), _edge_job(2, inputs=["d/../x"])]
        assert upstream_edges(jobs).edges[2] == [(1, "x")]


class TestEarliestFailedJob:
    def test_a_null_finish_sorts_first(self, db: Session, run: Run) -> None:
        db.add(
            RunJob(
                run_id=run.id,
                snakemake_job_id=1,
                rule="a",
                status=RunJobStatus.FAILED,
                finished_at=TS,
            )
        )
        db.add(
            RunJob(
                run_id=run.id,
                snakemake_job_id=2,
                rule="b",
                status=RunJobStatus.FAILED,
                finished_at=None,
            )
        )
        db.commit()

        run = _reload(db, run)
        failed = earliest_failed_job(db, run.id)
        assert failed is not None
        assert failed.snakemake_job_id == 2
        assert failed is failed_jobs_of(run)[0]

    def test_returns_none_without_a_failed_job(self, db: Session, run: Run) -> None:
        apply_events(db, run, [job_info(1), job_finished(1, ts=T1)])
        db.commit()

        assert earliest_failed_job(db, run.id) is None


def _evidence_job(db: Session, event: JobError):
    run = _run(db)
    failures = apply_events(db, run, [event]).failures
    db.commit()
    (job,) = _reload(db, run).jobs
    return job, failures, run


class TestApplyEventsEvidence:
    def test_scheduler_log_cause_and_class(self, db: Session) -> None:
        event = evidence.job_error_event(
            7,
            external_jobid="5346061",
            sections=[
                ("rule-log", "logs/solve.log", ""),
                (
                    "scheduler-log",
                    "logs/slurm-5346061.out",
                    evidence.SCHEDULER_LOG_ZENODO_504,
                ),
            ],
            sacct=None,
        )
        job, failures, _ = _evidence_job(db, event)

        assert failures == []
        assert job.cause == evidence.ZENODO_CAUSE
        assert job.cause_class == RunJobCauseClass.EXTERNAL_TRANSIENT
        assert job.scheduler_job_id == "5346061"
        assert job.traceback.index("logs/solve.log") < job.traceback.index(
            "scheduler job 5346061, "
        )
        assert job.error_message.startswith(f"{evidence.ZENODO_CAUSE}\n")

    def test_sacct_oom_without_sections(self, db: Session) -> None:
        event = evidence.job_error_event(
            7, external_jobid="5346061", sections=[], sacct=evidence.SACCT_OOM
        )
        job, _, _ = _evidence_job(db, event)

        assert job.cause_class == RunJobCauseClass.RESOURCE_KILL
        assert job.traceback == (
            "== scheduler verdict (sacct job 5346061) ==\n"
            "State: OUT_OF_MEMORY\n"
            "ExitCode: 0:125\n"
            "Reason: None"
        )
        assert job.cause == "Slurm job 5346061 ended OUT_OF_MEMORY (exit code 0:125)"

    def test_paired_traceback_keeps_exception_and_leads(self, db: Session) -> None:
        event = evidence.job_error_event(
            7,
            external_jobid=None,
            sections=[("rule-log", "logs/solve.log", evidence.RULE_LOG_NOISE)],
            sacct=None,
        )
        event = dataclasses.replace(
            event,
            exception="ValueError: boom",
            traceback="Traceback (most recent call last):\nValueError: boom",
        )
        job, failures, _ = _evidence_job(db, event)

        assert failures == []
        assert job.cause == "ValueError: boom"
        assert job.error_message.startswith("ValueError: boom\n")
        assert job.traceback.startswith("Traceback (most recent call last):")
        assert job.traceback.index("Traceback") < job.traceback.index(TAIL_HEADER)

    def test_label_shows_the_tail_and_full_size(self, db: Session) -> None:
        event = _job_error(
            7,
            external_jobid="5346061",
            sections=[
                Section(kind="rule-log", path="big.log", size=10240, tail="b" * 4096),
                Section(kind="scheduler-log", path="s.out", size=3, tail="abc"),
            ],
        )
        job, _, _ = _evidence_job(db, event)

        assert job.traceback.startswith(
            f"{TAIL_HEADER}big.log (last 4096 of 10240 bytes) =="
        )
        assert (
            f"{TAIL_HEADER}s.out (scheduler job 5346061, last 3 of 3 bytes) =="
            in job.traceback
        )

    def test_replay_is_idempotent(self, db: Session, run: Run) -> None:
        event = evidence.job_error_event(
            7,
            external_jobid="5346061",
            sections=[
                ("scheduler-log", "logs/s.out", evidence.SCHEDULER_LOG_ZENODO_504)
            ],
            sacct=evidence.SACCT_OOM,
        )
        apply_events(db, run, [event])
        db.commit()
        (first,) = _reload(db, run).jobs
        snapshot = (
            first.traceback,
            first.error_message,
            first.cause,
            first.cause_class,
        )
        apply_events(db, run, [event])
        db.commit()
        (second,) = _reload(db, run).jobs
        assert snapshot == (
            second.traceback,
            second.error_message,
            second.cause,
            second.cause_class,
        )


def test_every_event_kind_through_the_plugin_into_rows(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real handler -> JSONL -> `parse_events` -> `apply_events`: rows,
    progress, rulegraph, cache, benchmark and `run.error` in one sequence."""
    monkeypatch.chdir(tmp_path)
    cache_root = tmp_path / "cache"
    cache_root.mkdir()
    cached = cache_root / "abc"
    cached.write_text("cached")
    (tmp_path / "out.txt").symlink_to(cached)
    bench = tmp_path / "bench.tsv"
    bench.write_text("s\tmax_rss\tcpu_time\tio_in\tio_out\n12.5\t100.0\t10.0\t1.5\t-\n")

    def record(event: str, **attrs: object) -> logging.LogRecord:
        log_record = logging.LogRecord("snakemake", logging.INFO, "", 0, "", (), None)
        log_record.event = event
        log_record.created = TS.timestamp()
        log_record.thread = 1
        for key, value in attrs.items():
            setattr(log_record, key, value)
        return log_record

    events_path = tmp_path / "events.jsonl"

    handler = LogHandler(
        common_settings=object(),
        settings=LogHandlerSettings(
            events=str(events_path), cache_root=str(cache_root)
        ),
    )
    for log_record in [
        record("workflow_started"),
        record("rulegraph", rulegraph={"nodes": ["a"]}),
        record(
            "job_info",
            jobid=1,
            rule_name="solve",
            output=["out.txt"],
            benchmark=str(bench),
            log=["logs/1.log"],
            reason="Missing output files",
        ),
        record("job_info", jobid=2, rule_name="prepare"),
        record("job_started", jobs=[1, 2]),
        record("job_finished", job_id=1),
        record("error", msg=_TRACEBACK, exception="FileExistsError"),
        record("job_error", msg="Error in rule prepare:", jobid=2, log=[]),
        record("progress", done=1, total=2),
    ]:
        if log_record.event == "job_started":
            # ctime cannot be backdated, so touch events until mtime passes it.
            fs_clock_past(cached.stat().st_ctime_ns, events_path)
        handler.emit(log_record)
    handler.close()

    run = _run(db)
    applied = apply_events(db, run, parse_events(events_path.read_text()).events)
    db.commit()

    assert applied.schema_mismatch is None
    run = _reload(db, run)
    assert (run.jobs_finished, run.total_job_count) == (1, 2)
    assert run.rulegraph == {"nodes": ["a"]}
    assert run.error == _EXCEPTION_LINE
    solve, prepare = run.jobs
    assert solve.status == RunJobStatus.COMPLETED
    assert solve.cache == RunJobCache.HIT
    assert solve.reason == "Missing output files"
    assert solve.log_path == "logs/1.log"
    assert (solve.wall_seconds, solve.max_rss_mb, solve.cpu_seconds) == (
        12.5,
        100.0,
        10.0,
    )
    assert (solve.io_in_mb, solve.io_out_mb) == (1.5, None)
    assert prepare.status == RunJobStatus.FAILED
    assert prepare.traceback == _TRACEBACK
    assert prepare.error_message == f"{_EXCEPTION_LINE}\nError in rule prepare:"


def test_plugin_to_bundle_verdict_chain(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Plugin `job_error` line -> `parse_events` -> `apply_events` ->
    `failed_jobs_block` and bundle settlement, on the Zenodo-504 failure."""
    work = tmp_path / "work"
    (work / "logs/slurm").mkdir(parents=True)
    (work / "logs/solve.log").write_text("")
    (work / "logs/slurm/smk-build_gas_input_locations-5346061.out").write_text(
        evidence.SCHEDULER_LOG_ZENODO_504
    )
    monkeypatch.chdir(work)
    bin_dir = tmp_path / "bin"
    evidence.write_sacct_stub(bin_dir, "FAILED|1:0|None")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    events_path = tmp_path / "events.jsonl"
    handler = LogHandler(
        common_settings=object(),
        settings=LogHandlerSettings(events=str(events_path)),
    )
    log_record = logging.LogRecord("snakemake", logging.ERROR, "", 0, "", (), None)
    log_record.event = "job_error"
    log_record.msg = "Error in rule build_gas_input_locations:"
    log_record.jobid = 3
    log_record.rule_name = "build_gas_input_locations"
    log_record.log = ["logs/solve.log"]
    log_record.aux = {"external_jobid": 5346061}
    log_record.thread = 1
    handler.emit(log_record)
    handler.close()

    run, project, _session = failed_run_with_job(db, tmp_path, None)
    events = parse_events(events_path.read_text()).events
    assert apply_events(db, run, events).failures == []
    db.commit()
    db.refresh(run)

    (job,) = run.jobs
    assert job.scheduler_job_id == "5346061"
    assert job.cause_class == RunJobCauseClass.EXTERNAL_TRANSIENT
    assert job.cause == evidence.ZENODO_CAUSE
    rule_log = job.traceback.index(TAIL_HEADER + "logs/solve.log")
    scheduler_log = job.traceback.index("scheduler job 5346061, ")
    verdict = job.traceback.index(VERDICT_HEADER)
    assert rule_log < scheduler_log < verdict
    assert "State: FAILED" in job.traceback[verdict:]

    assert "[external-transient]" in failed_jobs_block(project, [job])
    assert settle_study_run(db, run).verdict == "transient"


CAUSE_CLASSES = [c.value for c in RunJobCauseClass]


def test_diagnosis_admits_every_cause_class() -> None:
    for cause_class in CAUSE_CLASSES:
        diagnosis = DiagnosisReport.model_validate_json(
            json.dumps(
                {
                    "outcome": "diagnosed",
                    "run_id": "r",
                    "cause": "c",
                    "cause_class": cause_class,
                    "plain_summary": "s",
                }
            )
        )
        assert diagnosis.cause_class == RunJobCauseClass(cause_class)


class TestUpstreamEdges:
    def test_edge_names_the_joining_path_sorted_and_without_self(self) -> None:
        jobs = [
            _edge_job(3, inputs=["b", "a", "own"], outputs=["own"]),
            _edge_job(2, outputs=["b"]),
            _edge_job(1, outputs=["a"]),
        ]
        assert upstream_edges(jobs).edges[3] == [(1, "a"), (2, "b")]

    def test_a_quadratic_join_stops_at_the_limit(self) -> None:
        jobs = [_edge_job(i, inputs=["a"], outputs=["a"]) for i in range(20_000)]

        started = time.perf_counter()
        graph = upstream_edges(jobs)
        elapsed = time.perf_counter() - started
        with memory_limit(100):
            upstream_edges(jobs)

        assert graph.truncated
        assert sum(map(len, graph.edges.values())) == 100_000
        assert elapsed < 5

    def test_long_paths_stop_at_the_character_limit(self) -> None:
        path = "a" * 4096
        jobs = [_edge_job(i, inputs=[path], outputs=[path]) for i in range(317)]

        graph = upstream_edges(jobs)

        assert graph.truncated
        kept = sum(len(p) for found in graph.edges.values() for _, p in found)
        assert 10_000_000 - 4096 < kept <= 10_000_000

    @pytest.mark.parametrize(
        ("limit", "expected"),
        [
            pytest.param(
                4,
                (
                    {1: [], 2: [(1, "a")], 3: [(1, "a"), (1, "b"), (2, "a")], 4: []},
                    False,
                ),
                id="exactly-the-limit",
            ),
            pytest.param(
                3,
                ({1: [], 2: [(1, "a")], 3: [(1, "a"), (2, "a")], 4: []}, True),
                id="cut-in-path-then-producer-order",
            ),
            pytest.param(
                1,
                ({1: [], 2: [(1, "a")], 3: [], 4: []}, True),
                id="later-jobs-keep-an-empty-entry",
            ),
        ],
    )
    def test_the_limit(
        self,
        limit: int,
        expected: tuple[dict[int, list[tuple[int, str]]], bool],
    ) -> None:
        jobs = [
            _edge_job(1, outputs=["b", "a"]),
            _edge_job(2, inputs=["a"], outputs=["a"]),
            _edge_job(3, inputs=["b", "./a", "a"]),
            _edge_job(4),
        ]
        assert upstream_edges(jobs, max_edges=limit) == expected
