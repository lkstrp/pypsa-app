"""Run job launch: happy path, terminal outcomes, retries, transient tail errors."""

from __future__ import annotations

import hashlib
import uuid
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import (
    ConflictError,
    DomainError,
    NotFoundError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.models import (
    Project,
    Run,
    RunJobStatus,
    RunStatus,
)
from pypsa_app.backend.schemas.store import SnapshotPublish
from pypsa_app.backend.services.runs import console
from pypsa_app.backend.services.runs.compute import BackendBusyError
from pypsa_app.backend.services.runs.console import _files
from pypsa_app.backend.services.runs.record import job_rows
from pypsa_app.backend.services.runs.status import (
    REASON_BACKEND_UNREACHABLE,
    REASON_GIT_UNREADABLE,
    REASON_JOB_UNKNOWN,
    REASON_NONZERO_EXIT,
    REASON_PREPARATION_FAILED,
    REASON_PROCESS_DIED,
    REASON_SUBMIT_FAILED,
)
from pypsa_app.backend.services.store.snapshots import publish_snapshot
from pypsa_app.backend.services.store.tier import durable_tier
from pypsa_app.backend.workdir.paths import exclude_app_dir, project_dir
from pypsa_app.worker.jobs import run as run_job
from pypsa_app.worker.jobs.run import _launch, _monitor
from runner import _control as control
from runner._backend import ShellBackend
from runner._config import RunnerConfig
from runner._events import SCHEMA_VERSION, JobError, parse_events
from runner._models import JobCreate, JobStatusResponse, TailResponse
from tests.support.events import (
    TS,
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
from tests.support.git import git, mark_checkout
from tests.support.settings import settings_override
from tests.support.timing import fast_timing

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


from tests.worker.jobs.run.helpers import (
    RunWorld,
    _adopt,
    _backend,
    _execute,
    _make_checkout_dir,
    _project,
    _queued_run,
    _running_run,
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
    )
    event_tick_1 = jsonl(job_info(1), job_started(1))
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

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    assert row.started_at is not None
    assert row.completed_at is not None
    assert row.exit_code == 0
    assert row.git_sha == "abc123"
    assert row.telemetry_missing is False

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
    db: Session, events: list[str], *, adopt: bool = False
) -> tuple[Run, FakeComputeBackend]:
    project = _project(db)
    _make_checkout_dir(project)
    backend_row = _backend(db)
    run = (
        _running_run(db, project, backend_row)
        if adopt
        else _queued_run(db, project, backend_row)
    )
    fake = FakeComputeBackend(
        statuses=[
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="exited", exit_code=0),
        ],
        events=events,
    )
    install_fake_backend(fake)
    if adopt:
        await _adopt(run)
    else:
        await _execute(run)
    db.expire_all()
    return db.get(Run, run.id), fake


def _events_tail_calls(fake: FakeComputeBackend) -> int:
    return sum(1 for stream, _ in fake.tail_calls if stream == "events")


@pytest.mark.parametrize("adopt", [False, True])
async def test_schema_mismatch_stops_telemetry_and_marks_the_run_missing(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    *,
    adopt: bool,
) -> None:
    caplog.set_level("WARNING", logger=_monitor.logger.name)
    row, fake = await _run_with_events(
        db,
        [jsonl(workflow_started(SCHEMA_VERSION + 1), job_info(1)), jsonl(job_info(2))],
        adopt=adopt,
    )

    assert row.status is RunStatus.COMPLETED
    assert row.telemetry_missing is True
    assert job_rows(db, row.id) == []
    assert _events_tail_calls(fake) == 1
    warnings = [r for r in caplog.records if "telemetry stops" in r.getMessage()]
    assert len(warnings) == 1
    assert f"schema version {SCHEMA_VERSION + 1}" in warnings[0].getMessage()


async def test_matching_header_keeps_telemetry(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    row, fake = await _run_with_events(
        db, [jsonl(workflow_started(), job_info(1)), jsonl(job_started(1))]
    )

    assert row.telemetry_missing is False
    assert len(job_rows(db, row.id)) == 1
    assert _events_tail_calls(fake) > 1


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


@pytest.mark.parametrize(
    ("status", "run_status", "exit_code", "reason"),
    [
        pytest.param(
            JobStatusResponse(job_id="x", state="exited", exit_code=1),
            RunStatus.FAILED,
            1,
            REASON_NONZERO_EXIT.format(code=1),
            id="nonzero",
        ),
        pytest.param(
            JobStatusResponse(job_id="x", state="exited", exit_code=1, reason="x"),
            RunStatus.FAILED,
            1,
            "x",
            id="nonzero-with-a-control-file-reason",
        ),
        pytest.param(
            JobStatusResponse(job_id="x", state="exited", exit_code=None),
            RunStatus.FAILED,
            None,
            REASON_PROCESS_DIED,
            id="no-exit-code",
        ),
        pytest.param(
            JobStatusResponse(job_id="x", state="exited", exit_code=0, reason="x"),
            RunStatus.COMPLETED,
            0,
            None,
            id="zero-ignores-a-control-file-reason",
        ),
    ],
)
async def test_an_exited_job_settles_the_row_by_its_exit_code(
    db: Session,
    run_world: RunWorld,
    status: JobStatusResponse,
    run_status: RunStatus,
    exit_code: int | None,
    reason: str | None,
) -> None:
    project, backend_row = run_world
    run = _queued_run(db, project, backend_row)
    install_fake_backend(FakeComputeBackend([status]))

    if run_status is RunStatus.FAILED:
        with pytest.raises(run_job.WorkflowFailedError):
            await _execute(run)
    else:
        await _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is run_status
    assert row.exit_code == exit_code
    assert row.status_reason == reason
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


@pytest.mark.parametrize("kind", [ConflictError, UnprocessableError])
async def test_launch_refusal_detail_becomes_the_reason_without_a_retry(
    db: Session, kind: type[DomainError], run_world: RunWorld
) -> None:
    project, backend_row = run_world
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend([kind("profile missing")])
    install_fake_backend(fake)

    with pytest.raises(kind):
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


async def test_transient_errors_under_threshold_keep_polling(
    db: Session, monkeypatch: pytest.MonkeyPatch, run_world: RunWorld
) -> None:
    project, backend_row = run_world
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [
            JobStatusResponse(job_id="x", state="running"),
            UnavailableError("backend restarting"),
            UnavailableError("backend restarting"),
            JobStatusResponse(job_id="x", state="exited", exit_code=0),
        ]
    )
    install_fake_backend(fake)

    await _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED


async def test_consecutive_transient_errors_past_threshold_marks_row_crashed(
    db: Session, run_world: RunWorld
) -> None:
    project, backend_row = run_world
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [
            JobStatusResponse(job_id="x", state="running"),
            *([UnavailableError("still down")] * 10),
        ]
    )
    install_fake_backend(fake)

    with pytest.raises(run_job.WorkflowFailedError):
        await _execute(run, fast_timing(max_monitor_errors=3))

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CRASHED
    assert row.status_reason == REASON_BACKEND_UNREACHABLE


# --- launch retries -----------------------------------------------------------


async def test_create_failing_transiently_twice_then_succeeding_is_retried(
    db: Session, monkeypatch: pytest.MonkeyPatch, run_world: RunWorld
) -> None:
    project, backend_row = run_world
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [
            UnavailableError("backend restarting"),
            UnavailableError("backend restarting"),
            JobStatusResponse(job_id="x", state="exited", exit_code=0),
        ]
    )
    install_fake_backend(fake)

    await _execute(run)

    assert len(fake.created) == 3
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED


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


def _handed(fake: FakeComputeBackend) -> list[str | None]:
    return [spec.git_sha for _job_id, spec in fake.created]


async def test_store_mode_hands_over_the_current_snapshots_commit(
    db: Session,
) -> None:
    project = _project(db)
    hub_sha = _commit_checkout(project)
    for version, sha in enumerate(("a" * 40, "b" * 64), start=1):
        body = SnapshotPublish(version=version, cause="write", git_sha=sha, files=[])
        publish_snapshot(db, durable_tier(), project.id, body)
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


async def test_shared_mode_hands_over_the_checkouts_commit(db: Session) -> None:
    project = _project(db)
    sha = _commit_checkout(project)
    run = _queued_run(db, project, _backend(db))
    fake = _one_shot_fake()
    install_fake_backend(fake)

    await _execute(run)

    assert _handed(fake) == [sha]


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


# --- transient tail errors mid-monitor -----------------------------------


async def test_transient_tail_error_mid_monitor_keeps_polling_no_fail_no_cancel(
    db: Session, monkeypatch: pytest.MonkeyPatch, run_world: RunWorld
) -> None:
    """A transient error tailing console neither fails the run nor cancels a healthy
    job, it counts toward the status-blip threshold and the tick retries.
    """
    project, backend_row = run_world
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        statuses=[JobStatusResponse(job_id="x", state="running")] * 5
        + [JobStatusResponse(job_id="x", state="exited", exit_code=0)],
        console=[UnavailableError("tail backend down"), "after-retry\n"],
    )
    install_fake_backend(fake)

    await _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    assert fake.cancelled == []
    log_text = console.tail(run.id, 1 << 20)
    assert "after-retry\n" in log_text


async def test_transient_tail_error_on_the_exited_tick_retries_not_abandons(
    db: Session, monkeypatch: pytest.MonkeyPatch, run_world: RunWorld
) -> None:
    """A transient error draining the final (already-exited) tick is retried, so the row
    ends COMPLETED with the whole log.
    """
    project, backend_row = run_world
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        statuses=[JobStatusResponse(job_id="x", state="exited", exit_code=0)],
        console=[UnavailableError("tail backend down"), "the-full-line\n"],
    )
    install_fake_backend(fake)

    await _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    assert fake.cancelled == []
    log_text = console.tail(run.id, 1 << 20)
    assert log_text == "the-full-line\n"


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


# --- the project pin -------------------------------------------------------


async def test_a_run_never_moves_the_project_pin(db: Session, tmp_path: Path) -> None:
    project = _project(db, workflow_sha="sha1")
    _make_checkout_dir(project)
    backend_row = _backend(db)

    second = _queued_run(db, project, backend_row)
    fake2 = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0, git_sha="sha2")]
    )
    install_fake_backend(fake2)
    await _execute(second)
    db.expire_all()
    assert db.get(Project, project.id).workflow_sha == "sha1"

    reg_dir = tmp_path / "registered"
    mark_checkout(reg_dir)
    reg_project = _project(db, path=str(reg_dir), workflow_sha="pinned")
    reg_run = _queued_run(db, reg_project, backend_row, workflow=str(reg_dir))
    fake3 = FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0, git_sha="sha3")]
    )
    install_fake_backend(fake3)
    await _execute(reg_run)
    db.expire_all()
    assert db.get(Project, reg_project.id).workflow_sha == "pinned"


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
        backend_id=uuid.uuid4(),
        backend_name="b",
        workdir=Path("/tmp/does-not-matter"),
        in_place=False,
        workflow_url="https://example.invalid/wf.git",
        configfile=None,
        snakemake_args=None,
        keep=[],
    )

    text, offset, _ = await _monitor._drain(backend, spec, "console", 0)

    assert text == first + second
    assert backend.calls == 2
    assert offset == len(first.encode("utf-8")) + len(second.encode("utf-8"))


async def test_drain_applies_an_event_line_over_the_tail_limit() -> None:
    """A running job's event line longer than one chunk arrives whole, and the
    events after it are not held back until the run exits."""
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
        backend_id=uuid.uuid4(),
        backend_name="b",
        workdir=Path(workdir),
        in_place=False,
        workflow_url="https://example.invalid/wf.git",
        configfile=None,
        snakemake_args=None,
        keep=[],
    )

    text, offset, _ = await _monitor._drain(backend, spec, "events", 0)

    assert parse_events(text) == [big, job_started(1)]
    assert offset == len(content.encode())


async def _drain_console(output: bytes, *, running: bool) -> tuple[str, int, bool]:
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

    text, offset, _ = await _drain_console(output, running=False)

    assert text == output.decode()
    assert offset == len(output)


async def test_drain_of_a_running_console_stops_after_its_chunk_budget() -> None:
    """Steady newline-free output yields the monitor after one bounded drain."""
    output = b"a" * (console.TAIL_LIMIT * (_monitor._LIVE_DRAIN_CHUNKS + 4))

    _, offset, _ = await _drain_console(output, running=True)

    assert offset == console.TAIL_LIMIT * _monitor._LIVE_DRAIN_CHUNKS
