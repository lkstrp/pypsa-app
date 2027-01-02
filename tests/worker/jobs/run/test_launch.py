"""Run job launch: happy path, terminal outcomes, retries, transient tail errors."""

from __future__ import annotations

import asyncio
import hashlib
import os
import subprocess
import uuid
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import (
    ConflictError,
    NotFoundError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import (
    Project,
    Run,
    RunJobStatus,
    RunStatus,
    RunTransfer,
    StorePublishRequest,
)
from pypsa_app.backend.schemas.store import SnapshotPublish
from pypsa_app.backend.services.projects.history import commit_pending
from pypsa_app.backend.services.projects.publish import publish_project
from pypsa_app.backend.services.runs import console
from pypsa_app.backend.services.runs.compute import BackendBusyError
from pypsa_app.backend.services.runs.console import _files
from pypsa_app.backend.services.runs.dispatch import (
    RunCreateParams,
    dispatch_run,
)
from pypsa_app.backend.services.runs.queries import run_response
from pypsa_app.backend.services.runs.record import job_rows
from pypsa_app.backend.services.runs.status import (
    REASON_COMMIT_FAILED,
    REASON_GIT_UNREADABLE,
    REASON_JOB_UNKNOWN,
    REASON_PREPARATION_FAILED,
    REASON_SUBMIT_FAILED,
)
from pypsa_app.backend.services.store.snapshots import commit_proposal
from pypsa_app.backend.services.store.tier import durable_tier
from pypsa_app.backend.workdir import history
from pypsa_app.backend.workdir.paths import (
    exclude_app_dir,
    project_dir,
    rebuild_marker,
)
from pypsa_app.worker.jobs import run as run_job
from pypsa_app.worker.jobs.run import _launch, _monitor
from runner import _control as control
from runner._backend import ShellBackend
from runner._config import RunnerConfig
from runner._events import SCHEMA_VERSION, JobError, ParsedEvents, parse_events
from runner._models import JobCreate, JobStatusResponse, TailResponse
from tests.support.events import (
    TS,
    cap_job_rows,
    job_finished,
    job_info,
    job_started,
    jsonl,
    progress,
    workflow_started,
)
from tests.support.fakes.compute import (
    FakeComputeBackend,
    install_fake_backend,
)
from tests.support.fakes.transport import FakeTransport
from tests.support.git import block_app_ref, git
from tests.support.jobs import assert_one_archive_log
from tests.support.settings import settings_override
from tests.support.timing import FakeClock, fast_timing
from tests.support.users import add_user, editor_access

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


from tests.worker.jobs.run.helpers import (
    RunWorld,
    _backend,
    _claim,
    _execute,
    _make_checkout_dir,
    _project,
    _queued_run,
    _user_cancel,
    bucket_mode,  # noqa: F401 fixture
)

# --- happy path -------------------------------------------------------------


async def test_walks_queued_running_completed_with_console_and_job_rows(
    db: Session, monkeypatch: pytest.MonkeyPatch, run_world: RunWorld
) -> None:
    project, backend_row = run_world
    run = _queued_run(
        db,
        project,
        backend_row,
        configfile="config/test.yaml",
        snakemake_args=["--keep-going"],
        keep=["/data/"],
    )
    event_tick_1 = jsonl(workflow_started(), job_info(1), job_started(1))
    event_tick_2 = jsonl(job_finished(1, ts=TS + timedelta(seconds=5)), progress(1, 1))
    fake = FakeComputeBackend(
        statuses=[
            JobStatusResponse(job_id="x", state="queued"),
            JobStatusResponse(job_id="x", state="running", git_sha="abc123"),
            JobStatusResponse(
                job_id="x",
                state="exited",
                exit_code=0,
                git_sha="abc123",
            ),
        ],
        console=["line one\n", "line two\n"],
        events=[event_tick_1, event_tick_2],
    )
    install_fake_backend(fake)

    await _execute(run)

    assert fake.created[0][1].workdir_path == str(project_dir(project))
    assert fake.created[0][1].configfile == "config/test.yaml"
    assert fake.created[0][1].snakemake_args == ["--keep-going"]
    assert fake.created_keep == [["/data/"]]

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    assert row.started_at is not None
    assert row.completed_at is not None
    assert row.exit_code == 0
    assert row.git_sha == "abc123"
    assert row.telemetry_missing is False
    assert_one_archive_log(run.id)
    # The project's pin is the user's, a run never moves it.
    assert db.get(Project, project.id).workflow_sha is None

    log_text = console.tail(run.id, 1 << 20)
    assert log_text == "line one\nline two\n"
    # The exited job's final drain proved the log whole for the archiver.
    assert _files.is_complete(run.id)

    jobs = job_rows(db, run.id)
    assert len(jobs) == 1
    assert jobs[0].rule == "solve"
    assert jobs[0].status is RunJobStatus.COMPLETED
    assert row.jobs_finished == 1
    assert row.total_job_count == 1

    # Both console tail calls carried their offset forward, never re-reading
    # from 0 on the second tick.
    console_offsets = [
        offset for stream, offset in fake.tail_calls if stream == "console"
    ]
    assert console_offsets == [0, len("line one\n")]


def _one_shot_fake() -> FakeComputeBackend:
    return FakeComputeBackend(
        statuses=[JobStatusResponse(job_id="x", state="exited", exit_code=0)],
    )


def _enable_tokens(host: str) -> None:
    settings_override(
        mode="server",
        infra={
            "database_url": "postgresql://u:p@db/app",
            "redis_url": "redis://cache:6379/0",
        },
        app={"base_url": f"https://{host}"},
        store={
            "bucket_endpoint": "http://garage:3900",
            "bucket_name": "pypsa",
            "bucket_access_key_id": "key",
            "bucket_secret_access_key": "secret",
        },
    )


async def test_mints_one_token_and_stores_only_its_hash(
    db: Session, run_world: RunWorld
) -> None:
    _enable_tokens("app.example")
    project, backend_row = run_world
    run = _queued_run(db, project, backend_row)
    fake = _one_shot_fake()
    install_fake_backend(fake)

    await _execute(run)

    spec = fake.created[0][1]
    assert spec.store_host == "app.example"
    assert spec.store_token
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.store_token_hash == hashlib.sha256(spec.store_token.encode()).hexdigest()


async def test_a_hash_with_no_backend_job_behind_it_is_replaced(
    db: Session, run_world: RunWorld
) -> None:
    # The worker that minted it died before `create`, so its plaintext is gone.
    _enable_tokens("app.example")
    project, backend_row = run_world
    run = _queued_run(db, project, backend_row, store_token_hash="a" * 64)
    fake = FakeComputeBackend(
        statuses=[
            NotFoundError("no job"),
            JobStatusResponse(job_id="x", state="exited", exit_code=0),
        ],
    )
    install_fake_backend(fake)

    await _execute(run)

    token = fake.created[0][1].store_token
    assert token
    db.expire_all()
    assert (
        db.get(Run, run.id).store_token_hash
        == hashlib.sha256(token.encode()).hexdigest()
    )


@pytest.mark.parametrize(
    "probe",
    [
        pytest.param(JobStatusResponse(job_id="x", state="running"), id="job-exists"),
        pytest.param(UnavailableError("down"), id="backend-unreachable"),
    ],
)
async def test_a_hash_is_kept_unless_the_backend_reports_no_job(
    db: Session, probe: JobStatusResponse | Exception, run_world: RunWorld
) -> None:
    # A job an earlier attempt created holds the hashed token, `create` hands it back.
    _enable_tokens("app.example")
    project, backend_row = run_world
    run = _queued_run(db, project, backend_row, store_token_hash="a" * 64)
    fake = FakeComputeBackend(
        statuses=[probe, JobStatusResponse(job_id="x", state="exited", exit_code=0)],
    )
    install_fake_backend(fake)

    await _execute(run)

    assert fake.created[0][1].store_token is None
    db.expire_all()
    assert db.get(Run, run.id).store_token_hash == "a" * 64


async def test_a_replaced_hash_follows_the_token_of_an_adopted_job(
    db: Session, run_world: RunWorld
) -> None:
    # The probe missed a launch still staging, and `create` handed that job back.
    _enable_tokens("app.example")
    project, backend_row = run_world
    run = _queued_run(db, project, backend_row, store_token_hash="a" * 64)
    fake = FakeComputeBackend(
        statuses=[
            NotFoundError("no job"),
            JobStatusResponse(job_id="x", state="running", store_token_digest="a" * 64),
            JobStatusResponse(job_id="x", state="exited", exit_code=0),
        ],
    )
    fake.adopts = True
    install_fake_backend(fake)

    await _execute(run)

    assert fake.created[0][1].store_token
    db.expire_all()
    assert db.get(Run, run.id).store_token_hash == "a" * 64


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
async def test_no_token_when_tokens_are_disabled_but_the_upstream_host_is_passed(
    db: Session, run_world: RunWorld
) -> None:
    settings_override(app={"upstream_url": "https://hosted.example"})
    project, backend_row = run_world
    run = _queued_run(db, project, backend_row)
    fake = _one_shot_fake()
    install_fake_backend(fake)

    await _execute(run)

    spec = fake.created[0][1]
    assert spec.store_host == "hosted.example"
    assert spec.store_token is None
    db.expire_all()
    assert db.get(Run, run.id).store_token_hash is None


# --- terminal outcomes --------------------------------------------------------


async def _run_with_events(
    db: Session, events: list[str]
) -> tuple[Run, FakeComputeBackend]:
    project = _project(db)
    _make_checkout_dir(project)
    run = _queued_run(db, project, _backend(db))
    fake = FakeComputeBackend(
        statuses=[
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="exited", exit_code=0),
        ],
        events=events,
    )
    install_fake_backend(fake)
    await _execute(run)
    db.expire_all()
    return db.get(Run, run.id), fake


def _events_tail_calls(fake: FakeComputeBackend) -> int:
    return sum(1 for stream, _ in fake.tail_calls if stream == "events")


async def test_schema_mismatch_stops_telemetry_and_marks_the_run_missing(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("WARNING", logger=_monitor.logger.name)
    row, fake = await _run_with_events(
        db,
        [jsonl(workflow_started(SCHEMA_VERSION + 1), job_info(1)), jsonl(job_info(2))],
    )

    assert row.status is RunStatus.COMPLETED
    assert row.telemetry_missing is True
    assert job_rows(db, row.id) == []
    assert _events_tail_calls(fake) == 1
    warnings = [r for r in caplog.records if "telemetry stops" in r.getMessage()]
    assert len(warnings) == 1
    assert f"schema version {SCHEMA_VERSION + 1}" in warnings[0].getMessage()


async def test_one_invalid_line_is_skipped_and_the_rest_applied(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("WARNING")
    text = (
        jsonl(job_info(1))
        + '{"event": "job_info", "jobid": "x"}\n'
        + jsonl(job_info(2))
    )
    row, _ = await _run_with_events(db, [text])

    assert row.telemetry_missing is False
    assert len(job_rows(db, row.id)) == 2
    assert any("line 2" in r.getMessage() for r in caplog.records)


# Fills a whole tail chunk, so the fake needs an empty entry to end the drain.
_OVERSIZED = "x" * 65_537 + "\n"


async def test_each_drain_adds_its_dropped_lines_to_the_run(db: Session) -> None:
    row, _ = await _run_with_events(
        db,
        [jsonl(job_info(1)) + _OVERSIZED, "", _OVERSIZED + jsonl(job_info(2)), ""],
    )

    assert row.telemetry_dropped == 2
    assert len(job_rows(db, row.id)) == 2


async def test_the_job_cap_is_logged_once_per_run(
    db: Session, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    cap_job_rows(monkeypatch, 1)
    caplog.set_level("WARNING", logger=_monitor.logger.name)
    row, _ = await _run_with_events(
        db, [jsonl(job_info(1), job_info(2)), jsonl(job_info(3))]
    )

    assert row.telemetry_dropped == 2
    [warning] = [r.getMessage() for r in caplog.records if "job rows" in r.getMessage()]
    assert str(row.id) in warning


async def test_a_run_over_every_limit_completes_and_reports_what_it_dropped(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap_job_rows(monkeypatch, 2)
    row, _ = await _run_with_events(
        db,
        [
            jsonl(job_info(1, shellcmd="x" * 20_000))
            + _OVERSIZED
            + jsonl(job_started(1), job_started(2), job_started(3), job_finished(1)),
            "",
        ],
    )

    assert row.status is RunStatus.COMPLETED
    first, second = job_rows(db, row.id)
    assert (first.snakemake_job_id, first.status) == (1, RunJobStatus.COMPLETED)
    assert first.shellcmd == "x" * 16_384
    assert (second.snakemake_job_id, second.status) == (2, RunJobStatus.RUNNING)
    response = run_response(db, row, editor_access(row.project))
    assert response.telemetry_dropped == 3


async def test_a_failed_exit_settles_the_row_with_its_code_and_reason(
    db: Session, run_world: RunWorld
) -> None:
    project, backend_row = run_world
    run = _queued_run(db, project, backend_row)
    install_fake_backend(
        FakeComputeBackend(
            [JobStatusResponse(job_id="x", state="exited", exit_code=1, reason="x")]
        )
    )

    with pytest.raises(run_job.WorkflowFailedError):
        await _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert (row.status, row.exit_code) == (RunStatus.FAILED, 1)
    assert row.status_reason == "x"
    assert row.telemetry_missing is True


async def test_failed_job_row_carries_the_rule_log_tail_after_the_run(
    db: Session, monkeypatch: pytest.MonkeyPatch, run_world: RunWorld
) -> None:
    project, backend_row = run_world
    run = _queued_run(db, project, backend_row)
    events = jsonl(
        job_info(1),
        JobError(
            ts=TS,
            jobid=1,
            message="Error in rule solve:",
            exception=None,
            traceback=None,
            log=["logs/solve.log"],
            external_jobid=None,
            sections=[],
            sacct=None,
        ),
    )
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=1)],
        events=[events],
    )
    fake.workdir_files["logs/solve.log"] = (
        'Traceback (most recent call last):\n  File "a.py"\nValueError: infeasible\n'
    )
    install_fake_backend(fake)

    with pytest.raises(run_job.WorkflowFailedError):
        await _execute(run)

    db.expire_all()
    (job,) = job_rows(db, run.id)
    assert "== tail of logs/solve.log" in job.traceback
    assert job.error_message == "ValueError: infeasible\nError in rule solve:"


async def test_an_env_that_does_not_install_fails_the_run_before_any_create(
    db: Session, run_world: RunWorld
) -> None:
    class _NoEnv(FakeComputeBackend):
        async def ensure_env(self, workdir: str) -> None:
            msg = "pixi install failed"
            raise UnprocessableError(msg)

    project, backend_row = run_world
    run = _queued_run(db, project, backend_row)
    fake = _NoEnv()
    install_fake_backend(fake)

    with pytest.raises(UnprocessableError):
        await _execute(run)

    assert fake.created == []
    db.expire_all()
    row = db.get(Run, run.id)
    assert (row.status, row.status_reason) == (RunStatus.FAILED, "pixi install failed")


async def test_launch_refusal_detail_becomes_the_reason_without_a_retry(
    db: Session, run_world: RunWorld
) -> None:
    project, backend_row = run_world
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend([ConflictError("profile missing")])
    install_fake_backend(fake)

    with pytest.raises(ConflictError):
        await _execute(run)

    assert len(fake.created) == 1
    # Cancel runs even when create raised, as it looks like a later launch failure.
    assert set(fake.cancelled) == {str(run.id)}
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.status_reason == "profile missing"


async def test_job_not_found_mid_monitor_marks_row_crashed(
    db: Session, monkeypatch: pytest.MonkeyPatch, run_world: RunWorld
) -> None:
    project, backend_row = run_world
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [
            JobStatusResponse(job_id="x", state="running"),
            NotFoundError("gone"),
        ]
    )
    install_fake_backend(fake)

    with pytest.raises(run_job.WorkflowFailedError):
        await _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CRASHED
    assert row.status_reason == REASON_JOB_UNKNOWN
    assert row.telemetry_missing is None


async def test_transient_errors_are_polled_through_without_losing_output(
    db: Session, run_world: RunWorld
) -> None:
    """A failing status poll or console drain is retried, also on the exited tick."""
    project, backend_row = run_world
    run = _queued_run(db, project, backend_row)
    running = JobStatusResponse(job_id="x", state="running")
    down = UnavailableError("backend restarting")
    fake = FakeComputeBackend(
        [
            running,  # create
            down,
            running,
            running,
            JobStatusResponse(job_id="x", state="exited", exit_code=0),
        ],
        console=[down, "one\n", down, "two\n"],
    )
    install_fake_backend(fake)

    await _execute(run)

    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.COMPLETED
    assert fake.cancelled == []
    assert console.tail(run.id, 1 << 20) == "one\ntwo\n"


# --- launch retries -----------------------------------------------------------


async def test_a_transient_create_error_is_retried_after_the_launch_pause(
    db: Session, run_world: RunWorld
) -> None:
    project, backend_row = run_world
    run = _queued_run(db, project, backend_row)
    down = UnavailableError("backend restarting")
    fake = FakeComputeBackend(
        [down, down, JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(fake)
    clock = FakeClock()

    await _execute(
        run, fast_timing(clock, launch_retry_seconds=5.0, busy_poll_seconds=1234.0)
    )

    assert len(fake.created) == 3
    assert fake.created_keep == [[]] * 3
    assert clock.now == 10.0
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.COMPLETED


def _commit_checkout(project: Project) -> str:
    """Make the project's workdir a real checkout with one commit."""
    wd = project_dir(project)
    wd.mkdir(parents=True, exist_ok=True)
    git("init", "-b", "main", cwd=wd)
    exclude_app_dir(wd)
    (wd / "Snakefile").write_text("rule all:\n")
    git("add", ".", cwd=wd)
    git("commit", "-m", "init", cwd=wd)
    return git("rev-parse", "HEAD", cwd=wd)


def _filled_checkout(db: Session, project: Project) -> str:
    """Give a provisioned project a checkout and record its pin."""
    project.workflow_sha = _commit_checkout(project)
    db.commit()
    return project.workflow_sha


def _handed(fake: FakeComputeBackend) -> list[str | None]:
    return [spec.git_sha for _job_id, spec in fake.created]


@pytest.mark.usefixtures("bucket_mode")
async def test_snapshot_travel_hands_over_the_current_snapshots_commit(
    db: Session,
) -> None:
    project = _project(db)
    hub_sha = _commit_checkout(project)
    for base, sha in enumerate(("a" * 40, "b" * 64)):
        body = SnapshotPublish(base_version=base, cause="write", git_sha=sha, files=[])
        commit_proposal(
            db,
            durable_tier(),
            project.id,
            body,
            caller_run_id=None,
            acknowledge=False,
        )
        db.commit()
    run = _queued_run(db, project, _backend(db))
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0, git_sha="b" * 64)],
        shares_storage=False,
    )
    install_fake_backend(fake)

    await _execute(run)

    assert hub_sha != "b" * 64
    assert _handed(fake) == ["b" * 64]
    db.expire_all()
    assert db.get(Run, run.id).git_sha == "b" * 64
    assert db.get(Run, run.id).transfer is RunTransfer.BUCKET


async def test_shared_mode_hands_over_the_checkouts_commit(db: Session) -> None:
    project = _project(db)
    sha = _commit_checkout(project)
    run = _queued_run(db, project, _backend(db))
    fake = _one_shot_fake()
    install_fake_backend(fake)
    assert run.transfer is None

    await _execute(run)

    assert _handed(fake) == [sha]
    db.expire_all()
    assert db.get(Run, run.id).transfer is RunTransfer.IN_PLACE


async def test_a_registered_folder_hands_over_the_app_refs_commit(
    db: Session, tmp_path: Path
) -> None:
    wd = tmp_path / "registered"
    wd.mkdir()
    project = _project(db, path=str(wd))
    head = _commit_checkout(project)
    (wd / "Snakefile").write_text("rule changed:\n")
    commit = history.commit_paths(
        project, None, author=history.ASSISTANT, subject="change", trailers=[]
    )
    run = _queued_run(db, project, _backend(db), workflow=str(wd))
    fake = _one_shot_fake()
    install_fake_backend(fake)

    await _execute(run)

    assert _handed(fake) == [commit]
    assert commit != head


async def test_a_run_launches_the_config_of_its_folder_not_the_edited_pick(
    db: Session,
) -> None:
    project = _project(db)
    _filled_checkout(db, project)
    wd = project_dir(project)
    (wd / "mine.yaml").write_text("a: 1\n")
    user = add_user(db)
    run = await dispatch_run(
        db,
        access=editor_access(project, user),
        backend=_backend(db),
        params=RunCreateParams(workflow="w", configfile="mine.yaml"),
    )
    (wd / "mine.yaml").write_text("a: 2\n")
    fake = _one_shot_fake()
    install_fake_backend(fake)

    await _execute(run)

    configfile = f"runs/{run.id}/config.yaml"
    assert [spec.configfile for _, spec in fake.created] == [configfile]
    assert (wd / configfile).read_text() == "a: 1\n"


def test_a_run_config_changed_while_queued_is_put_back_before_launch(
    db: Session,
) -> None:
    project = _project(db)
    _filled_checkout(db, project)
    wd = project_dir(project)
    (wd / "mine.yaml").write_text("a: 1\n")
    run = asyncio.run(
        dispatch_run(
            db,
            access=editor_access(project, add_user(db)),
            backend=_backend(db),
            params=RunCreateParams(workflow="w", configfile="mine.yaml"),
        )
    )
    config = wd / f"runs/{run.id}/config.yaml"
    config.write_text("a: 2\n")
    fake = _one_shot_fake()
    install_fake_backend(fake)

    run_job.entry(run.id)

    assert config.read_text() == "a: 1\n"
    assert _handed(fake) == [run.git_sha]


def _committed_bytes(wd: Path, spec: str) -> bytes:
    return subprocess.run(
        ["git", "show", spec], cwd=wd, check=True, capture_output=True
    ).stdout


@pytest.mark.parametrize("change", ["edited", "deleted"])
@pytest.mark.parametrize("when", ["queued", "launching"])
async def test_a_run_record_changed_before_launch_is_put_back(
    db: Session, change: str, when: str
) -> None:
    project = _project(db)
    _filled_checkout(db, project)
    wd = project_dir(project)
    (wd / "mine.yaml").write_text("a: 1\n")
    # Not ASCII, so the commit is compared byte for byte.
    (wd / "d\u00e4ta.csv").write_text("x")
    run = await dispatch_run(
        db,
        access=editor_access(project, add_user(db)),
        backend=_backend(db),
        params=RunCreateParams(workflow="w", configfile="mine.yaml"),
    )
    path = f"runs/{run.id}/record.yaml"
    dispatched = (wd / path).read_bytes()

    def tamper() -> None:
        if change == "edited":
            (wd / path).write_text("id: other\n")
        else:
            (wd / path).unlink()
        # Committed as a turn ending meanwhile would.
        commit_pending(project.id, user_id=None)

    class _ChangedMeanwhile(FakeComputeBackend):
        async def ensure_env(self, workdir: str) -> None:
            if when == "launching":
                tamper()

    if when == "queued":
        tamper()
    fake = _ChangedMeanwhile(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(fake)

    await _execute(run)

    # The backend reports the commit it was handed, which becomes the run's `git_sha`.
    [launched] = _handed(fake)
    assert _committed_bytes(wd, f"{launched}:{path}") == dispatched
    assert (wd / path).read_bytes() == dispatched


@pytest.mark.parametrize("shares_storage", [True, False], ids=["local", "remote"])
def test_a_change_made_while_queued_is_committed_and_launched(
    db: Session, *, shares_storage: bool
) -> None:
    project = _project(db)
    pin = _filled_checkout(db, project)
    run = _queued_run(db, project, _backend(db), git_sha=pin)
    (project_dir(project) / "Snakefile").write_text("rule changed:\n")
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)],
        shares_storage=shares_storage,
    )
    install_fake_backend(fake)

    run_job.entry(run.id)

    commit = git("rev-parse", "HEAD", cwd=project_dir(project))
    assert commit != pin
    assert _handed(fake) == [commit]


@pytest.mark.usefixtures("bucket_mode")
def test_a_half_rebuilt_workdir_is_finished_before_the_commit(db: Session) -> None:
    project = _project(db)
    pin = _filled_checkout(db, project)
    publish_project(project.id)
    wd = project_dir(project)
    (wd / "Snakefile").unlink()
    rebuild_marker(wd).touch()
    run = _queued_run(db, project, _backend(db), git_sha=pin)
    fake = _one_shot_fake()
    install_fake_backend(fake)

    run_job.entry(run.id)

    assert _handed(fake) == [pin]
    assert (wd / "Snakefile").read_text() == "rule all:\n"


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")
def test_a_run_names_the_file_its_commit_refused(db: Session, tmp_path: Path) -> None:
    wd = tmp_path / "registered"
    project = _project(db, path=str(wd))
    _commit_checkout(project)
    run = _queued_run(db, project, _backend(db), workflow=str(wd))
    (wd / "secret.yaml").write_text("a: 1\n")
    (wd / "secret.yaml").chmod(0)
    install_fake_backend(_one_shot_fake())

    run_job.entry(run.id)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status == RunStatus.FAILED
    assert row.status_reason.startswith(
        "The app has no permission to read 'secret.yaml'"
    )


def test_a_failing_commit_at_launch_fails_the_run(db: Session, tmp_path: Path) -> None:
    wd = tmp_path / "registered"
    project = _project(db, path=str(wd))
    _commit_checkout(project)
    run = _queued_run(db, project, _backend(db), workflow=str(wd))
    (wd / "Snakefile").write_text("rule changed:\n")
    block_app_ref(wd, project.id)
    fake = _one_shot_fake()
    install_fake_backend(fake)

    run_job.entry(run.id)

    db.expire_all()
    row = db.get(Run, run.id)
    assert (row.status, row.status_reason) == (
        RunStatus.FAILED,
        REASON_COMMIT_FAILED,
    )
    assert fake.created == []


@pytest.mark.usefixtures("bucket_mode")
def test_an_adopted_run_keeps_its_stored_kind(db: Session) -> None:
    project = _project(db)
    _filled_checkout(db, project)
    run = _queued_run(db, project, _backend(db))
    run.status = RunStatus.RUNNING
    run.transfer = RunTransfer.IN_PLACE
    db.commit()
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)],
        shares_storage=False,
    )
    install_fake_backend(fake)

    run_job.entry(run.id)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.transfer is RunTransfer.IN_PLACE
    assert row.status is RunStatus.COMPLETED
    # Settled in place, as the hub snapshots the workdir, no proposal is awaited.
    request = sa.select(StorePublishRequest.run_id)
    assert db.scalars(request).all() == [run.id]
    assert queue.open_job(db, "delivery", run.id) is None


def test_an_adopted_run_commits_nothing(db: Session) -> None:
    project = _project(db)
    pin = _filled_checkout(db, project)
    run = _queued_run(db, project, _backend(db))
    run.status = RunStatus.RUNNING
    db.commit()
    (project_dir(project) / "Snakefile").write_text("rule changed:\n")
    install_fake_backend(_one_shot_fake())

    run_job.entry(run.id)

    assert git("rev-parse", "HEAD", cwd=project_dir(project)) == pin


@pytest.mark.parametrize("busy", [False, True], ids=["unavailable", "busy"])
async def test_only_a_busy_host_makes_a_retried_launch_read_the_commit_again(
    db: Session, *, busy: bool
) -> None:
    project = _project(db)
    sha = _commit_checkout(project)

    class _CheckoutMovesOn(FakeComputeBackend):
        async def create(
            self, job_id: str, spec: JobCreate
        ) -> tuple[JobStatusResponse, bool]:
            try:
                return await super().create(job_id, spec)
            finally:
                wd = project_dir(project)
                git("commit", "--allow-empty", "-m", "later", cwd=wd)

    run = _queued_run(db, project, _backend(db))
    fake = _CheckoutMovesOn(
        [
            BackendBusyError("no free slot")
            if busy
            else UnavailableError("backend restarting"),
            JobStatusResponse(job_id="x", state="exited", exit_code=0),
        ]
    )
    install_fake_backend(fake)

    await _execute(run)

    second = git("rev-parse", "HEAD~1", cwd=project_dir(project)) if busy else sha
    assert (second != sha) is busy
    assert _handed(fake) == [sha, second]


@pytest.mark.parametrize("during", ["busy", "install"])
async def test_a_change_made_while_launching_is_committed_and_launched(
    db: Session, during: str
) -> None:
    project = _project(db)
    pin = _filled_checkout(db, project)
    wd = project_dir(project)

    class _EditedMeanwhile(FakeComputeBackend):
        async def ensure_env(self, workdir: str) -> None:
            if during == "install" or self.created:
                (wd / "Snakefile").write_text("rule changed:\n")

    run = _queued_run(db, project, _backend(db), git_sha=pin)
    fake = _EditedMeanwhile(
        [
            *([BackendBusyError("no free slot")] if during == "busy" else []),
            JobStatusResponse(job_id="x", state="exited", exit_code=0),
        ]
    )
    install_fake_backend(fake)

    await _execute(run)

    launched = _handed(fake)[-1]
    assert git("show", f"{launched}:Snakefile", cwd=wd) == "rule changed:"


async def test_a_run_config_changed_while_launching_is_put_back(db: Session) -> None:
    project = _project(db)
    pin = _filled_checkout(db, project)
    wd = project_dir(project)
    run = _queued_run(db, project, _backend(db), git_sha=pin, config_snapshot="a: 1\n")
    path = f"runs/{run.id}/config.yaml"

    class _EditedMeanwhile(FakeComputeBackend):
        async def ensure_env(self, workdir: str) -> None:
            (wd / path).parent.mkdir(parents=True, exist_ok=True)
            (wd / path).write_text("a: 2\n")

    fake = _EditedMeanwhile(
        [
            BackendBusyError("no free slot"),
            JobStatusResponse(job_id="x", state="exited", exit_code=0),
        ]
    )
    install_fake_backend(fake)

    await _execute(run)

    launched = _handed(fake)
    assert [git("show", f"{sha}:{path}", cwd=wd) for sha in launched] == ["a: 1"] * 2
    assert (wd / path).read_text() == "a: 1\n"


async def test_a_failing_commit_while_launching_fails_the_run(
    db: Session, tmp_path: Path
) -> None:
    wd = tmp_path / "registered"
    project = _project(db, path=str(wd))
    _commit_checkout(project)

    class _EditedDuringInstall(FakeComputeBackend):
        async def ensure_env(self, workdir: str) -> None:
            (wd / "Snakefile").write_text("rule changed:\n")
            block_app_ref(wd, project.id)

    run = _queued_run(db, project, _backend(db), workflow=str(wd))
    fake = _EditedDuringInstall(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(fake)

    with pytest.raises(run_job.PreparationError):
        await _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert (row.status, row.status_reason) == (
        RunStatus.FAILED,
        REASON_COMMIT_FAILED,
    )
    assert fake.created == []


async def test_the_commit_is_read_after_the_environment_install(db: Session) -> None:
    project = _project(db)
    sha = _commit_checkout(project)

    class _CommitDuringInstall(FakeComputeBackend):
        async def ensure_env(self, workdir: str) -> None:
            git("commit", "--allow-empty", "-m", "later", cwd=Path(workdir))

    run = _queued_run(db, project, _backend(db))
    fake = _CommitDuringInstall(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(fake)

    await _execute(run)

    launched = git("rev-parse", "HEAD", cwd=project_dir(project))
    assert launched != sha
    assert _handed(fake) == [launched]


async def test_a_repository_without_commits_launches_without_one(db: Session) -> None:
    project = _project(db)
    wd = project_dir(project)
    wd.mkdir(parents=True)
    git("init", "-b", "main", cwd=wd)
    run = _queued_run(db, project, _backend(db))
    fake = _one_shot_fake()
    install_fake_backend(fake)

    await _execute(run)

    assert _handed(fake) == [None]
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.COMPLETED


@pytest.mark.parametrize("lost", ["HEAD", "objects"])
async def test_an_unreadable_repository_fails_the_run_and_names_the_git_state(
    db: Session, lost: str
) -> None:
    project = _project(db)
    _commit_checkout(project)
    path = project_dir(project) / ".git" / lost
    path.rename(path.with_name("lost"))
    run = _queued_run(db, project, _backend(db))
    fake = _one_shot_fake()
    install_fake_backend(fake)

    with pytest.raises(run_job.PreparationError):
        await _execute(run)

    assert fake.created == []
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.status_reason == REASON_GIT_UNREADABLE


async def test_launch_db_write_failing_after_create_still_cancels_the_live_job(
    db: Session, monkeypatch: pytest.MonkeyPatch, run_world: RunWorld
) -> None:
    """A `launch` whose `create()` succeeded but whose later status write raises must
    still cancel the live job.
    """
    project, backend_row = run_world
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend([JobStatusResponse(job_id="x", state="running")])
    install_fake_backend(fake)

    def _boom(*_args: object, **_kwargs: object) -> None:
        msg = "db write blew up"
        raise RuntimeError(msg)

    monkeypatch.setattr(_launch, "apply_backend_status", _boom)

    with pytest.raises(RuntimeError, match="db write blew up"):
        await _execute(run)

    assert len(fake.created) == 1
    assert set(fake.cancelled) == {str(run.id)}
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.status_reason == REASON_SUBMIT_FAILED


# --- preparation ---------------------------------------------------------


async def test_missing_checkout_fails_preparation_before_any_create_call(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)]
    )
    install_fake_backend(fake)

    with pytest.raises(run_job.PreparationError):
        await _execute(run)

    assert fake.created == []
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.status_reason == REASON_PREPARATION_FAILED
    assert row.transfer is None


# --- the project pin -------------------------------------------------------


# --- _drain: byte-limit vs character-limit -----------------------------------


class _ByteMismatchTailBackend:
    """A `.tail`-only stub whose chunks are scripted by encoded byte length, so a
    full-limit chunk of multi-byte UTF-8 has fewer characters than `TAIL_LIMIT`.
    """

    def __init__(self, chunks: list[str]) -> None:
        self._chunks = chunks
        self.calls = 0

    async def tail(
        self, job_id: str, workdir: str, stream: str, offset: int, limit: int = 65536
    ) -> TailResponse:
        text = self._chunks[self.calls]
        self.calls += 1
        consumed = len(text.encode("utf-8"))
        return TailResponse(
            stream=stream,
            offset=offset,
            next_offset=offset + consumed,
            data=text,
            exited=False,
            filled=consumed >= limit,
        )


async def test_drain_measures_consumed_bytes_not_characters() -> None:
    """A chunk that consumed exactly `TAIL_LIMIT` bytes must not read as a short final
    chunk, or a multi-chunk backlog loses its remainder.
    """
    # Each "é" is 2 UTF-8 bytes, so this is exactly TAIL_LIMIT bytes but only
    # half as many characters.
    first = "é" * (console.TAIL_LIMIT // 2)
    second = "tail-remainder"
    backend = _ByteMismatchTailBackend([first, second])
    spec = run_job.RunSpec(
        run_id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        user_id=None,
        backend_id=uuid.uuid4(),
        backend_name="b",
        workdir=Path("/tmp/does-not-matter"),
        in_place=False,
        workflow_url="https://example.invalid/wf.git",
        configfile=None,
        snakemake_args=None,
        keep=[],
    )

    batch = await _monitor._drain(backend, spec, "console", 0)

    assert batch.text == first + second
    assert backend.calls == 2
    assert batch.next_offset == len(first.encode("utf-8")) + len(second.encode("utf-8"))


async def test_drain_returns_an_event_line_over_the_tail_limit_whole() -> None:
    """A running job's event line longer than one chunk arrives whole, for the parser
    to count, and the events after it are not held back until the run exits."""
    run_id = uuid.uuid4()
    workdir, job_id = "/work/project", str(run_id)
    transport = FakeTransport()
    transport.mark_running(workdir, job_id)
    big = job_info(1, shellcmd="x" * (console.TAIL_LIMIT + 1000))
    content = jsonl(big, job_started(1))
    events_path = control.control_file(workdir, job_id, control.STREAM_FILES["events"])
    transport.files[str(events_path)] = content.encode()
    backend = ShellBackend(transport, RunnerConfig())
    spec = run_job.RunSpec(
        run_id=run_id,
        project_id=uuid.uuid4(),
        user_id=None,
        backend_id=uuid.uuid4(),
        backend_name="b",
        workdir=Path(workdir),
        in_place=False,
        workflow_url="https://example.invalid/wf.git",
        configfile=None,
        snakemake_args=None,
        keep=[],
    )

    batch = await _monitor._drain(backend, spec, "events", 0)

    assert batch.text == content
    assert parse_events(batch.text) == ParsedEvents([job_started(1)], 1)
    assert batch.next_offset == len(content.encode())


async def _drain_console(output: bytes, *, running: bool) -> console.Batch:
    """`_drain` of a job's console through a real `ShellBackend` on a fake transport."""
    run_id = uuid.uuid4()
    workdir, job_id = "/work/project", str(run_id)
    transport = FakeTransport()
    if running:
        transport.mark_running(workdir, job_id)
    else:
        transport.files[
            str(control.control_file(workdir, job_id, control.RUN_SCRIPT))
        ] = b"#!/bin/bash\n"
        transport.files[
            str(control.control_file(workdir, job_id, control.EXIT_FILE))
        ] = b"0"
    transport.files[str(control.control_file(workdir, job_id, control.CONSOLE_LOG))] = (
        output
    )
    spec = run_job.RunSpec(
        run_id=run_id,
        project_id=uuid.uuid4(),
        user_id=None,
        backend_id=uuid.uuid4(),
        backend_name="b",
        workdir=Path(workdir),
        in_place=False,
        workflow_url="https://example.invalid/wf.git",
        configfile=None,
        snakemake_args=None,
        keep=[],
    )
    return await _monitor._drain(
        ShellBackend(transport, RunnerConfig()), spec, "console", 0
    )


async def test_drain_reads_an_exited_console_past_a_utf8_boundary_cut() -> None:
    """A character across the chunk boundary shortens that chunk, not the log."""
    output = b"a" * (console.TAIL_LIMIT - 1) + "€".encode() + b"b" * 200_000

    batch = await _drain_console(output, running=False)

    assert batch.text == output.decode()
    assert batch.next_offset == len(output)


async def test_drain_of_a_running_console_stops_after_its_chunk_budget() -> None:
    """Steady newline-free output yields the monitor after one bounded drain."""
    output = b"a" * (console.TAIL_LIMIT * (_monitor._DRAIN_CHUNKS + 4))

    batch = await _drain_console(output, running=True)

    assert batch.next_offset == console.TAIL_LIMIT * _monitor._DRAIN_CHUNKS


# --- the drain of an exited run ----------------------------------------------


class _ExitedFilesBackend(FakeComputeBackend):
    """An exited job whose streams a real `ShellBackend` tails off fake files.

    `outage_at` makes that console tail call, counted from 1, fail once.
    """

    def __init__(
        self, *, console_log: bytes = b"", events: bytes = b"", outage_at: int = 0
    ) -> None:
        super().__init__(
            [JobStatusResponse(job_id="x", state="exited", exit_code=0)],
        )
        self._files = {
            control.RUN_SCRIPT: b"#!/bin/bash\n",
            control.EXIT_FILE: b"0",
            control.CONSOLE_LOG: console_log,
            control.STREAM_FILES["events"]: events,
        }
        self._outage_at = outage_at
        self._console_tails = 0

    async def tail(
        self,
        job_id: str,
        workdir: str,
        stream: str,
        offset: int,
        limit: int = 65536,
    ) -> TailResponse:
        self.tail_calls.append((stream, offset))
        if stream == "console":
            self._console_tails += 1
            if self._console_tails == self._outage_at:
                msg = "gone for a moment"
                raise UnavailableError(msg)
        transport = FakeTransport()
        for name, data in self._files.items():
            transport.files[str(control.control_file(workdir, job_id, name))] = data
        shell = ShellBackend(transport, RunnerConfig())
        return await shell.tail(job_id, workdir, stream, offset, limit)


async def _run_exited_files(
    db: Session, run_world: RunWorld, fake: _ExitedFilesBackend
) -> tuple[Run, list[float]]:
    """Execute a run on `fake`, returning its row and the monitor's sleeps."""
    run = _queued_run(db, *run_world)
    install_fake_backend(fake)
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    await _execute(run, fast_timing(sleep=sleep))
    db.expire_all()
    return db.get(Run, run.id), sleeps


async def test_an_exited_console_is_appended_in_bounded_batches_without_sleeping(
    db: Session, run_world: RunWorld
) -> None:
    run = _queued_run(db, *run_world)
    stored: list[tuple[int, bool]] = []  # the log's size and completeness at each read

    class _ObservesTheLog(_ExitedFilesBackend):
        async def tail(self, *args: object, **kwargs: object) -> TailResponse:
            if args[2] == "console":
                stored.append((_files.size(run.id), _files.is_complete(run.id)))
            return await super().tail(*args, **kwargs)

    output = b"a" * (console.TAIL_LIMIT * 40 - 1)
    install_fake_backend(_ObservesTheLog(console_log=output))
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)

    await _execute(run, fast_timing(sleep=sleep))

    batch = console.TAIL_LIMIT * 16
    assert (
        stored == [(0, False)] * 16 + [(batch, False)] * 16 + [(2 * batch, False)] * 8
    )
    assert (_files.size(run.id), _files.is_complete(run.id)) == (len(output), True)
    assert sleeps == []
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.COMPLETED


async def test_an_outage_between_batches_duplicates_no_byte(
    db: Session, run_world: RunWorld
) -> None:
    output = b"".join(b"%07d\n" % i for i in range(console.TAIL_LIMIT * 40 // 8))
    fake = _ExitedFilesBackend(console_log=output, outage_at=17)

    row, sleeps = await _run_exited_files(db, run_world, fake)

    assert len(sleeps) == 1
    assert _files.log_path(row.id).read_bytes() == output


@pytest.mark.parametrize(
    ("cancel_at", "outage", "expected"),
    [
        pytest.param(1, False, RunStatus.CANCELLED, id="still-running"),
        pytest.param(1, True, RunStatus.CANCELLED, id="still-running-outage"),
        pytest.param(17, False, RunStatus.COMPLETED, id="after-exit"),
        pytest.param(17, True, RunStatus.COMPLETED, id="after-exit-outage"),
    ],
)
async def test_only_a_cancel_seen_by_the_first_exited_tick_cancels(
    db: Session,
    run_world: RunWorld,
    *,
    cancel_at: int,
    outage: bool,
    expected: RunStatus,
) -> None:
    """Console tail call 1 is in the first exited tick, call 17 in the second."""
    run = _queued_run(db, *run_world)
    _claim(db, run)

    class _CancelsDuringTail(_ExitedFilesBackend):
        async def tail(self, *args: object, **kwargs: object) -> TailResponse:
            if args[2] == "console" and self._console_tails + 1 == cancel_at:
                with new_session() as other:
                    _user_cancel(run.id)(other)
            return await super().tail(*args, **kwargs)

    output = b"a" * (console.TAIL_LIMIT * 20)
    install_fake_backend(
        _CancelsDuringTail(console_log=output, outage_at=cancel_at if outage else 0)
    )

    await _execute(run, fast_timing())

    db.expire_all()
    assert db.get(Run, run.id).status is expected


@pytest.mark.parametrize("outage_at", [0, 3], ids=["no-outage", "outage"])
async def test_a_stop_deadline_does_not_cut_off_the_events_of_an_exited_job(
    db: Session, run_world: RunWorld, outage_at: int
) -> None:
    """Console tail call 3 is in the second exited tick, past the first deadline."""
    run = _queued_run(db, *run_world)
    _claim(db, run)

    class _ExitsAtTheDeadline(_ExitedFilesBackend):
        async def tail(self, *args: object, **kwargs: object) -> TailResponse:
            if not self.tail_calls:
                with new_session() as other:
                    _user_cancel(run.id)(other)
            return await super().tail(*args, **kwargs)

    lines = jsonl(*(job_info(i, shellcmd="x" * 1500) for i in range(1, 1501)))
    fake = _ExitsAtTheDeadline(events=lines.encode(), outage_at=outage_at)
    running = JobStatusResponse(job_id="x", state="running")
    fake._statuses = [running, running, *fake._statuses]
    install_fake_backend(fake)

    await _execute(run, fast_timing(settled_exit_timeout=1, monitor_interval=1))

    assert len(job_rows(db, run.id)) == 1500


async def test_events_crossing_batch_borders_are_each_applied_once(
    db: Session, run_world: RunWorld
) -> None:
    lines = jsonl(*(job_info(i, shellcmd="x" * 1500) for i in range(1, 1501)))
    assert len(lines) > 2 * 16 * console.TAIL_LIMIT
    fake = _ExitedFilesBackend(events=lines.encode())

    row, sleeps = await _run_exited_files(db, run_world, fake)

    assert [job.snakemake_job_id for job in job_rows(db, row.id)] == list(
        range(1, 1501)
    )
    assert row.telemetry_dropped == 0
    assert sleeps == []


async def test_an_exited_event_line_of_the_tail_limit_is_applied(
    db: Session, run_world: RunWorld
) -> None:
    empty = len(jsonl(job_info(2, shellcmd="")).rstrip("\n"))
    long_line = jsonl(job_info(2, shellcmd="x" * (console.TAIL_LIMIT - empty)))
    assert len(long_line) == console.TAIL_LIMIT + 1
    events = jsonl(job_info(1)) + long_line + jsonl(job_info(3))

    row, _ = await _run_exited_files(
        db, run_world, _ExitedFilesBackend(events=events.encode())
    )

    assert [job.snakemake_job_id for job in job_rows(db, row.id)] == [1, 2, 3]


class _LongEventsBackend(FakeComputeBackend):
    """An exited job whose events file, generated chunk by chunk, passes 256 MiB.

    Chunk 1 holds job 1, chunk 4097, the first past 256 MiB, holds job 2, and the
    rest are blank lines.
    """

    def __init__(self) -> None:
        super().__init__([JobStatusResponse(job_id="x", state="exited", exit_code=0)])

    async def tail(
        self,
        job_id: str,
        workdir: str,
        stream: str,
        offset: int,
        limit: int = 65536,
    ) -> TailResponse:
        if stream != "events":
            return await super().tail(job_id, workdir, stream, offset, limit)
        self.tail_calls.append((stream, offset))
        chunk = offset // limit + 1
        job = {1: 1, 4097: 2}.get(chunk)
        line = jsonl(job_info(job)) if job else ""
        return TailResponse(
            stream=stream,
            offset=offset,
            data=line + " " * (limit - len(line) - 1) + "\n",
            next_offset=offset + limit,
            exited=True,
            filled=chunk < 4100,
        )


async def test_events_past_256_mib_are_not_read(
    db: Session, caplog: pytest.LogCaptureFixture, run_world: RunWorld
) -> None:
    caplog.set_level("WARNING", logger=_monitor.logger.name)
    run = _queued_run(db, *run_world)
    fake = _LongEventsBackend()
    install_fake_backend(fake)

    await _execute(run, fast_timing())

    db.expire_all()
    assert [job.snakemake_job_id for job in job_rows(db, run.id)] == [1]
    assert _events_tail_calls(fake) == 4096
    assert db.get(Run, run.id).telemetry_missing is False
    warnings = [r for r in caplog.records if "events limit" in r.getMessage()]
    assert len(warnings) == 1


async def test_a_tail_that_never_reads_exited_does_not_hold_the_monitor(
    db: Session, run_world: RunWorld
) -> None:
    class _TailStillRunning(FakeComputeBackend):
        async def tail(self, *args: object, **kwargs: object) -> TailResponse:
            chunk = await super().tail(*args, **kwargs)
            return chunk.model_copy(update={"exited": False})

    fake = _TailStillRunning(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)],
        console=["still here\n"],
    )
    run = _queued_run(db, *run_world)
    install_fake_backend(fake)
    monitored = await asyncio.wait_for(_execute(run), 10)

    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.COMPLETED, monitored
