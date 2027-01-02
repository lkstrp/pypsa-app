"""The job child's decisions, in-process over the per-test database.

``child.main`` is called the way ``python -m pypsa_app.worker.child`` calls it;
``FakeComputeBackend`` stands in for the compute backend.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import uuid
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import event, select, text
from sqlalchemy.exc import OperationalError

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import NotFoundError, UnavailableError
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.jobs.queue import RUN_ATTEMPTS_CAP, TASK_ATTEMPTS_CAP
from pypsa_app.backend.models import (
    ComputeBackendRow,
    LedgerEntry,
    Project,
    Run,
    RunStatus,
    RuntimeSetting,
    StudyRun,
)
from pypsa_app.backend.services.runs.compute.adapter import ComputeAdapter
from pypsa_app.backend.services.runs.compute.resolve import (
    compute_backend_for,
    resolver,
)
from pypsa_app.backend.services.runs.status import (
    REASON_NONZERO_EXIT,
    REASON_WORKER_LOST,
    transition,
)
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.worker import child
from pypsa_app.worker.jobs import CHILD_KINDS, _stopping
from pypsa_app.worker.jobs import run as run_job
from pypsa_app.worker.jobs import settle as settle_job
from runner._models import JobStatusResponse, UsageSample
from runner.exechost.client import ExecHostClient
from tests.support.fakes.compute import (
    FakeComputeBackend,
    delete_run,
    install_fake_backend,
)
from tests.support.git import git, mark_checkout
from tests.support.jobs import assert_one_archive_log, drain_jobs
from tests.support.settings import drop_from_base, settings_override
from tests.support.study import study_of
from tests.support.users import add_user

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from sqlalchemy.orm import Session

WORKFLOW_URL = "https://example.invalid/workflow.git"


def _run(
    db: Session, status: RunStatus, *, kind: str = "slurm-ssh", **fields: object
) -> Run:
    project = Project(name=f"p-{uuid.uuid4().hex[:8]}")
    backend = ComputeBackendRow(
        name=f"b-{uuid.uuid4().hex[:6]}", type=kind, is_active=True
    )
    db.add_all([project, backend])
    db.flush()
    mark_checkout(project_dir(project))
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        backend_id=backend.id,
        workflow=WORKFLOW_URL,
        status=status,
        **fields,
    )
    db.add(run)
    queue.enqueue(db, "run", run.id, group_key=f"project:{project.id}")
    db.commit()
    return run


def _set_attempts(db: Session, kind: str, ref_id: uuid.UUID, attempts: int) -> None:
    job = queue.open_job(db, kind, ref_id)
    assert job is not None
    job.attempts = attempts
    db.commit()


def _fake_exited(**kwargs: object) -> FakeComputeBackend:
    return FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0, **kwargs)]
    )


def _settled(db: Session, run: Run) -> Run:
    db.expire_all()
    row = db.get(Run, run.id)
    assert row is not None
    return row


def test_adopts_a_running_row(db: Session) -> None:
    run = _run(db, RunStatus.RUNNING)
    fake = install_fake_backend(_fake_exited())

    assert child.main(["run", str(run.id)]) == 0

    assert fake.created == []
    assert set(fake.resolved_for) == {run.project_id}
    assert _settled(db, run).status is RunStatus.COMPLETED
    assert queue.open_job(db, "run", run.id) is None


def test_starts_a_queued_row(db: Session) -> None:
    run = _run(db, RunStatus.QUEUED)
    fake = install_fake_backend(
        FakeComputeBackend(
            [
                JobStatusResponse(job_id="x", state="running"),
                JobStatusResponse(job_id="x", state="exited", exit_code=0),
            ]
        ),
    )

    assert child.main(["run", str(run.id)]) == 0

    assert len(fake.created) == 1
    assert _settled(db, run).status is RunStatus.COMPLETED


def test_a_failed_run_still_exits_zero(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _run(db, RunStatus.RUNNING)
    install_fake_backend(
        FakeComputeBackend(
            [JobStatusResponse(job_id="x", state="exited", exit_code=1)]
        ),
    )

    assert child.main(["run", str(run.id)]) == 0

    row = _settled(db, run)
    assert (row.status, row.exit_code) == (RunStatus.FAILED, 1)
    assert row.status_reason == REASON_NONZERO_EXIT.format(code=1)
    assert row.completed_at is not None
    assert_one_archive_log(run.id)


@pytest.mark.parametrize("status", [RunStatus.RUNNING, RunStatus.QUEUED])
def test_a_run_past_the_attempts_cap_is_settled_crashed(
    db: Session, status: RunStatus
) -> None:
    run = _run(db, status)
    _set_attempts(db, "run", run.id, RUN_ATTEMPTS_CAP + 1)
    fake = install_fake_backend(_fake_exited())

    assert child.main(["run", str(run.id)]) == 0

    row = _settled(db, run)
    assert row.status is RunStatus.CRASHED
    assert row.status_reason == REASON_WORKER_LOST
    assert fake.created == []
    assert queue.open_job(db, "run", run.id) is None


@pytest.mark.parametrize("status", [RunStatus.RUNNING, RunStatus.QUEUED])
def test_a_run_past_the_attempts_cap_has_its_backend_job_stopped(
    db: Session, status: RunStatus
) -> None:
    run = _run(db, status)
    _set_attempts(db, "run", run.id, RUN_ATTEMPTS_CAP + 1)
    fake = install_fake_backend(_fake_exited())

    assert child.main(["run", str(run.id)]) == 0

    db.expire_all()
    stop = queue.open_job(db, "stop", run.id)
    assert stop is not None
    assert stop.group_key == f"run:{run.id}"

    assert drain_jobs(kinds=("stop",)) == 1

    db.expire_all()
    assert fake.cancelled == [str(run.id)]
    assert queue.open_job(db, "stop", run.id) is None


def test_a_run_past_the_attempts_cap_without_a_backend_job_closes_its_stop(
    db: Session,
) -> None:
    class _UnknownJob(FakeComputeBackend):
        async def cancel(self, job_id: str, workdir: str) -> JobStatusResponse:
            msg = "no such job"
            raise NotFoundError(msg)

    run = _run(db, RunStatus.RUNNING)
    _set_attempts(db, "run", run.id, RUN_ATTEMPTS_CAP + 1)
    install_fake_backend(_UnknownJob())

    assert child.main(["run", str(run.id)]) == 0
    assert drain_jobs(kinds=("stop",)) == 1

    db.expire_all()
    assert queue.open_job(db, "stop", run.id) is None


def test_a_run_at_the_attempts_cap_still_runs(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _run(db, RunStatus.RUNNING)
    _set_attempts(db, "run", run.id, RUN_ATTEMPTS_CAP)
    install_fake_backend(_fake_exited())

    assert child.main(["run", str(run.id)]) == 0

    assert _settled(db, run).status is RunStatus.COMPLETED


def test_a_settled_or_missing_run_only_closes_its_job(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    done = _run(db, RunStatus.COMPLETED)
    gone = uuid.uuid4()
    queue.enqueue(db, "run", gone, group_key=None)
    db.commit()
    fake = install_fake_backend(_fake_exited())

    assert child.main(["run", str(done.id)]) == 0
    assert child.main(["run", str(gone)]) == 0

    db.expire_all()
    assert queue.open_job(db, "run", done.id) is None
    assert queue.open_job(db, "run", gone) is None
    assert fake.created == []
    assert _settled(db, done).status is RunStatus.COMPLETED


class _StoppingFake(FakeComputeBackend):
    def __init__(self, stop: object) -> None:
        super().__init__([JobStatusResponse(job_id="x", state="running")])
        self._stop = stop

    async def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        if callable(self._stop):
            self._stop()
            # The SIGTERM handler cancels this task out of the sleep.
            try:
                async with asyncio.timeout(10):
                    await asyncio.Event().wait()
            except TimeoutError:
                pytest.fail("SIGTERM did not cancel the run task")
        raise run_job.WorkerStopping


def test_sigterm_outside_the_committed_region_stops_the_run(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _run(db, RunStatus.RUNNING)
    install_fake_backend(
        _StoppingFake(stop=lambda: os.kill(os.getpid(), signal.SIGTERM)),
    )
    before = signal.getsignal(signal.SIGTERM)

    assert child.main(["run", str(run.id)]) == 1

    assert signal.getsignal(signal.SIGTERM) is before
    row = _settled(db, run)
    assert (row.status, row.completed_at) == (RunStatus.RUNNING, None)
    assert queue.open_job(db, "run", run.id) is not None


class _StoppedAt(FakeComputeBackend):
    """The worker is stopped inside ``call``, after ``meanwhile`` ran."""

    def __init__(
        self,
        call: str,
        meanwhile: Callable[[], None],
        *,
        cancel_error: Exception | None = None,
    ) -> None:
        super().__init__([JobStatusResponse(job_id="x", state="running")])
        self._cancel_error = cancel_error

        async def stopped(*_args: object) -> None:
            meanwhile()
            os.kill(os.getpid(), signal.SIGTERM)
            try:
                async with asyncio.timeout(10):
                    await asyncio.Event().wait()
            except TimeoutError:
                pytest.fail("SIGTERM did not cancel the run task")

        setattr(self, call, stopped)

    async def cancel(self, job_id: str, workdir: str) -> JobStatusResponse:
        response = await super().cancel(job_id, workdir)
        if self._cancel_error is not None:
            raise self._cancel_error
        return response


# The status the run has when claimed, and the backend call the stop lands in.
_LAUNCH_AND_MONITOR = pytest.mark.parametrize(
    ("claimed", "call"),
    [(RunStatus.QUEUED, "create"), (RunStatus.RUNNING, "status")],
    ids=["launch", "monitor"],
)


@_LAUNCH_AND_MONITOR
def test_sigterm_after_the_row_was_deleted_cancels_the_job(
    db: Session, claimed: RunStatus, call: str
) -> None:
    run = _run(db, claimed)
    run_id = run.id
    fake = install_fake_backend(_StoppedAt(call, lambda: delete_run(run_id)))

    assert child.main(["run", str(run_id)]) == 1

    assert fake.cancelled == [str(run_id)]
    assert fake.deliveries == []
    db.expire_all()
    assert db.get(Run, run_id) is None
    assert queue.open_job(db, "stop", run_id) is None


def _settle_elsewhere(run_id: uuid.UUID) -> None:
    with new_session() as other:
        transition(other, run_id, RunStatus.CANCELLED, reason="settled elsewhere")
        other.commit()


@_LAUNCH_AND_MONITOR
@pytest.mark.parametrize(
    "cancel_error",
    [None, UnavailableError("exec host unreachable")],
    ids=["confirmed", "unconfirmed"],
)
def test_sigterm_on_a_settled_row_stops_the_job_and_writes_no_terminal(
    db: Session, claimed: RunStatus, call: str, cancel_error: Exception | None
) -> None:
    run = _run(db, claimed, vm_cpus=4)
    run_id = run.id
    fake = install_fake_backend(
        _StoppedAt(call, lambda: _settle_elsewhere(run_id), cancel_error=cancel_error)
    )

    assert child.main(["run", str(run_id)]) == 1

    assert fake.cancelled == [str(run_id)]
    assert fake.deliveries == []
    row = _settled(db, run)
    assert row.status_reason == "settled elsewhere"
    assert (row.stopped_at is None) == (cancel_error is not None)
    stop_job = queue.open_job(db, "stop", run_id)
    assert (stop_job is not None) == (cancel_error is not None)


@_LAUNCH_AND_MONITOR
def test_sigterm_on_a_live_row_sends_no_cancel(
    db: Session, claimed: RunStatus, call: str
) -> None:
    run = _run(db, claimed)
    fake = install_fake_backend(_StoppedAt(call, lambda: None))

    assert child.main(["run", str(run.id)]) == 1

    assert fake.cancelled == []
    assert _settled(db, run).completed_at is None
    assert queue.open_job(db, "run", run.id) is not None


def test_sigterm_with_an_unreadable_row_is_a_hand_over(
    db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    run = _run(db, RunStatus.RUNNING)
    run_id = run.id

    def unreadable(*_args: object) -> None:
        raise OperationalError("SELECT", {}, Exception("connection lost"))

    def settle_then_lose_the_next_read() -> None:
        _settle_elsewhere(run_id)
        event.listen(db.get_bind(), "before_cursor_execute", unreadable, once=True)

    fake = install_fake_backend(_StoppedAt("status", settle_then_lose_the_next_read))

    assert child.main(["run", str(run_id)]) == 1

    assert fake.cancelled == []
    assert f"Could not read the state of run {run_id}" in caplog.messages


def test_sigterm_after_the_terminal_write_does_not_cancel_the_backend_stop(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _run(db, RunStatus.RUNNING)

    class _YieldingStop(FakeComputeBackend):
        async def stop(self) -> None:
            os.kill(os.getpid(), signal.SIGTERM)
            await asyncio.sleep(0)

    install_fake_backend(
        _YieldingStop([JobStatusResponse(job_id="x", state="exited", exit_code=0)]),
    )

    assert child.main(["run", str(run.id)]) == 0

    assert _settled(db, run).status is RunStatus.COMPLETED


def test_sigterm_during_the_backend_stop_on_a_skip_path_exits_one(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _run(db, RunStatus.RUNNING)

    class _SigtermInStop(_StoppingFake):
        async def stop(self) -> None:
            os.kill(os.getpid(), signal.SIGTERM)
            try:
                async with asyncio.timeout(10):
                    await asyncio.Event().wait()
            except TimeoutError:
                pytest.fail("SIGTERM did not cancel the backend stop")

    install_fake_backend(_SigtermInStop(stop=None))

    assert child.main(["run", str(run.id)]) == 1

    assert _settled(db, run).status is RunStatus.RUNNING
    assert queue.open_job(db, "run", run.id) is not None


async def test_request_stop_ignores_a_settled_run() -> None:
    async def pending() -> None:
        async with asyncio.timeout(10):
            await asyncio.Event().wait()

    task = asyncio.ensure_future(pending())
    await asyncio.sleep(0)
    _stopping._gate.settled = True
    run_job.request_stop(task)
    await asyncio.sleep(0)

    assert not task.cancelled()
    assert not _stopping._gate.stopping
    task.cancel()


def test_stop_gate_raises_outside_and_is_deferred_inside() -> None:
    with pytest.raises(run_job.WorkerStopping):
        run_job.deliver_stop()
    with run_job.stop_deferred():
        run_job.deliver_stop()
    with pytest.raises(run_job.WorkerStopping):
        run_job.deliver_stop()


@pytest.fixture(autouse=True)
def _reset_stop_gate() -> None:
    _stopping._gate.settled = False
    _stopping._gate.stopping = False


async def test_request_stop_cancels_a_pending_task_unless_deferred() -> None:
    async def pending() -> None:
        async with asyncio.timeout(10):
            await asyncio.Event().wait()

    task = asyncio.ensure_future(pending())
    await asyncio.sleep(0)
    with run_job.stop_deferred():
        run_job.request_stop(task)
    await asyncio.sleep(0)
    assert not task.cancelled()
    assert not _stopping._gate.stopping

    run_job.request_stop(task)
    _stopping._gate.stopping = False
    with pytest.raises(asyncio.CancelledError):
        async with asyncio.timeout(10):
            await task


async def test_request_stop_ignores_a_finished_task() -> None:
    async def done() -> None:
        return None

    task = asyncio.ensure_future(done())
    await task
    run_job.request_stop(task)

    assert not _stopping._gate.stopping


def test_a_publish_of_a_project_that_is_gone_exits_settled(db: Session) -> None:
    assert child.main(["publish", str(uuid.uuid4())]) == queue.Outcome.SETTLED


def test_a_crashing_entry_exits_one(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(_ref_id: uuid.UUID) -> int:
        raise RuntimeError

    monkeypatch.setattr(child, "child_entry", lambda _kind: boom)

    assert child.main(["reconcile", str(uuid.uuid4())]) == 1


def _bundle_run(db: Session, status: RunStatus = RunStatus.FAILED) -> Run:
    project = Project(name=f"p-{uuid.uuid4().hex[:8]}")
    db.add(project)
    db.flush()
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="w",
        status=status,
        study_id=study_of(db, project).id,
        configfile="x",
    )
    db.add(run)
    queue.enqueue(db, "settle", run.id, group_key=f"run:{run.id}")
    db.commit()
    return run


def test_a_settle_job_of_a_missing_run_only_closes_its_job(db: Session) -> None:
    run_id = uuid.uuid4()
    queue.enqueue(db, "settle", run_id, group_key=f"run:{run_id}")
    db.commit()

    assert child.main(["settle", str(run_id)]) == 0

    db.expire_all()
    assert queue.open_job(db, "settle", run_id) is None
    assert db.get(StudyRun, run_id) is None


def test_a_settle_job_writes_the_verdict_row(db: Session) -> None:
    run = _bundle_run(db)

    assert child.main(["settle", str(run.id)]) == 0

    db.expire_all()
    row = db.get(StudyRun, run.id)
    assert row is not None
    assert row.verdict == "infra-error"
    assert row.findings[0]["code"] == "study-run-unlinked"
    assert queue.open_job(db, "settle", run.id) is None


def test_a_settle_job_past_the_attempts_cap_writes_the_give_up_row(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _bundle_run(db)
    _set_attempts(db, "settle", run.id, TASK_ATTEMPTS_CAP + 1)
    monkeypatch.setattr(settle_job, "settle_study_run", pytest.fail)

    assert child.main(["settle", str(run.id)]) == 0

    db.expire_all()
    row = db.get(StudyRun, run.id)
    assert row is not None
    assert row.verdict == "infra-error"
    assert row.cause is None
    assert row.findings == [
        {
            "level": "fail",
            "code": "settlement-gave-up",
            "msg": f"settlement gave up after {TASK_ATTEMPTS_CAP + 1} attempts",
        }
    ]
    assert queue.open_job(db, "settle", run.id) is None


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["run"],
        ["bogus", str(uuid.uuid4())],
        ["turn", str(uuid.uuid4())],
        ["run", "not-a-uuid"],
    ],
    ids=["empty", "no-ref", "unknown-kind", "in-loop-kind", "bad-uuid"],
)
def test_bad_arguments_exit_two(argv: list[str]) -> None:
    assert child.main(argv) == 2


@pytest.mark.parametrize("kind", sorted(CHILD_KINDS))
def test_child_main_reaches_the_entry(
    db: Session, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[uuid.UUID] = []

    def spy(ref_id: uuid.UUID) -> int:
        seen.append(ref_id)
        return 0

    monkeypatch.setattr(child, "child_entry", lambda k: spy if k == kind else None)
    ref_id = uuid.uuid4()
    assert child.main([kind, str(ref_id)]) == 0
    assert seen == [ref_id]


def _store(db: Session, **values: object) -> None:
    """Store admin overrides, given as `<domain>={field: value}`."""
    for domain, fields in values.items():
        for field, value in fields.items():
            db.add(RuntimeSetting(key=f"{domain}.{field}", value=json.dumps(value)))
    db.commit()


_EXEC_FIELDS = ("runs.exec_runtime", "runs.exec_host_url", "runs.exec_host_secret")


def test_a_stored_exec_host_reaches_the_run_child(db: Session) -> None:
    settings_override(mode="server")
    drop_from_base(*_EXEC_FIELDS)
    _store(
        db,
        runs={
            "exec_runtime": "microvm",
            "exec_host_url": "http://stored-host:8000",
            "exec_host_secret": "s" * 16,
        },
    )
    run = _run(db, RunStatus.RUNNING, kind="local")
    built: list[object] = []

    def recording(row: ComputeBackendRow, project_id: uuid.UUID) -> FakeComputeBackend:
        built.append(compute_backend_for(row, project_id))
        return _fake_exited()

    resolver.install(recording)

    assert child.main(["run", str(run.id)]) == 0

    assert built
    for backend in built:
        assert isinstance(backend, ComputeAdapter)
        assert isinstance(backend._shell, ExecHostClient)
    assert settings.runs.exec_host_url == "http://stored-host:8000"


@pytest.fixture
def pixi_marker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A path that exists once anything ran the `pixi` on PATH."""
    marker = tmp_path / "pixi-ran"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    shim = bindir / "pixi"
    shim.write_text(f'#!/bin/bash\ntouch "{marker}"\n')
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    return marker


def _local_run_without_exec_host(db: Session, repo: Path, status: RunStatus) -> Run:
    """A run on `local` in a real checkout, in server mode with no exec host."""
    settings_override(mode="server")
    drop_from_base(*_EXEC_FIELDS)
    run = _run(db, status, kind="local")
    repo.mkdir()
    git("init", "-q", "-b", "main", cwd=repo)
    (repo / "Snakefile").write_text("rule all:\n    shell: 'true'\n")
    (repo / "pixi.lock").write_text("version: 6\n")
    git("add", ".", cwd=repo)
    git("commit", "-q", "-m", "init", cwd=repo)
    run.project.path = str(repo)
    db.commit()
    return run


def test_a_queued_run_without_an_exec_host_fails_and_starts_nothing(
    db: Session, tmp_path: Path, pixi_marker: Path
) -> None:
    run = _local_run_without_exec_host(db, tmp_path / "repo", RunStatus.QUEUED)

    assert child.main(["run", str(run.id)]) == 0

    row = _settled(db, run)
    assert row.status is RunStatus.FAILED
    assert "PYPSA_APP_RUNS_EXEC_HOST_URL" in row.status_reason
    assert queue.open_job(db, "run", run.id) is None
    assert not pixi_marker.exists()


def test_a_queued_run_with_a_broken_backends_file_is_left_for_a_retry(
    db: Session, tmp_path: Path
) -> None:
    backends = tmp_path / "backends.yaml"
    backends.write_text("backends: [")
    settings_override(runs={"backends_file": str(backends)})
    run = _run(db, RunStatus.QUEUED)

    assert child.main(["run", str(run.id)]) == 1

    row = _settled(db, run)
    assert row.status is RunStatus.QUEUED
    # The error's detail names the file's path, which the run API would show.
    assert row.status_reason is None
    assert queue.open_job(db, "run", run.id) is not None


def test_a_running_run_without_an_exec_host_is_left_for_a_retry(
    db: Session, tmp_path: Path, pixi_marker: Path
) -> None:
    run = _local_run_without_exec_host(db, tmp_path / "repo", RunStatus.RUNNING)

    assert child.main(["run", str(run.id)]) == 1

    assert _settled(db, run).status is RunStatus.RUNNING
    assert queue.open_job(db, "run", run.id) is not None
    assert not pixi_marker.exists()


def _metered_fake() -> FakeComputeBackend:
    return FakeComputeBackend(
        [JobStatusResponse(job_id="x", state="exited", exit_code=0)],
        usage_samples=[[UsageSample(job_id="j", unit="core_second", quantity=10)]],
    )


def test_a_stored_price_reaches_the_runs_ledger_row(db: Session) -> None:
    run = _run(db, RunStatus.RUNNING, user_id=add_user(db).id)
    _store(db, billing={"backend_core_hour_rates": {run.backend.name: 3.6}})
    install_fake_backend(_metered_fake())

    assert child.main(["run", str(run.id)]) == 0

    (entry,) = db.scalars(select(LedgerEntry))
    assert entry.unit_price == Decimal(1000)


def test_an_environment_price_wins_over_the_stored_one_in_the_child(
    db: Session,
) -> None:
    run = _run(db, RunStatus.RUNNING, user_id=add_user(db).id)
    settings_override(billing={"backend_core_hour_rates": {run.backend.name: 7.2}})
    _store(db, billing={"backend_core_hour_rates": {run.backend.name: 3.6}})
    install_fake_backend(_metered_fake())

    assert child.main(["run", str(run.id)]) == 0

    (entry,) = db.scalars(select(LedgerEntry))
    assert entry.unit_price == Decimal(2000)


def test_an_unreadable_settings_table_fails_the_child_before_its_entry(
    db: Session,
) -> None:
    run = _run(db, RunStatus.RUNNING)
    fake = install_fake_backend(_fake_exited())
    # A missing table reads as no overrides, one without its columns errors.
    with db.get_bind().begin() as conn:
        conn.execute(text("DROP TABLE runtime_settings"))
        conn.execute(text("CREATE TABLE runtime_settings (broken INTEGER)"))

    assert child.main(["run", str(run.id)]) == 1

    assert fake.tail_calls == []
    assert _settled(db, run).status is RunStatus.RUNNING
