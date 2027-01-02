"""Run job cancellation before and during the monitor, and the finalize order."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import (
    UnavailableError,
)
from pypsa_app.backend.models import (
    Project,
    Run,
    RunStatus,
    RunTransfer,
    utcnow,
)
from pypsa_app.backend.services.runs import console
from pypsa_app.backend.services.runs.status import (
    REASON_TIMED_OUT,
)
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.backend.workdir.record import read_stamp
from pypsa_app.worker.jobs import run as run_job
from pypsa_app.worker.jobs.run import _launch, _transfers
from pypsa_app.worker.timing import REAL
from runner._models import JobStatusResponse
from tests.support.fakes.compute import (
    FakeComputeBackend,
    install_fake_backend,
)
from tests.support.networks import check_by_study
from tests.support.timing import fast_timing

if TYPE_CHECKING:
    import pypsa
    from sqlalchemy.orm import Session


from tests.worker.jobs.run.helpers import (
    WORKFLOW_URL,
    RunWorld,
    _backend,
    _CancelsThenReports,
    _execute,
    _one_failed_status_read,
    _project,
    _queued_run,
    _RouteCancelsAfterFirstTick,
    _row_at_delivery,
)

# --- pre-terminal and mid-flight cancellation --------------------------------


async def test_row_already_cancelled_before_launch_creates_and_pulls_nothing(
    db: Session, monkeypatch: pytest.MonkeyPatch, run_world: RunWorld
) -> None:
    project, backend_row = run_world
    run = _queued_run(db, project, backend_row)
    run.status = RunStatus.CANCELLED
    run.status_reason = "already settled"
    db.commit()
    fake = FakeComputeBackend([JobStatusResponse(job_id="x", state="queued")])
    install_fake_backend(fake)

    await _execute(run)

    assert fake.created == []
    assert fake.cancelled == []
    assert fake.deliveries == []
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CANCELLED
    assert row.status_reason == "already settled"


async def test_row_cancelled_by_route_mid_monitor_does_not_double_fire(
    db: Session, monkeypatch: pytest.MonkeyPatch, run_world: RunWorld
) -> None:
    project, backend_row = run_world
    run = _queued_run(db, project, backend_row)
    fake = _RouteCancelsAfterFirstTick(
        [
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="exited", exit_code=0),
        ],
        run.id,
        shares_storage=False,
    )
    fake._console = ["tail-after-cancel\n"]
    install_fake_backend(fake)

    await _execute(run)

    assert fake.cancelled == [str(run.id)]
    assert len(fake.deliveries) == 1
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CANCELLED
    assert row.status_reason == "cancelled by route"
    assert row.telemetry_missing is None
    assert "tail-after-cancel\n" in console.tail(run.id, 1 << 20)


async def test_cancel_racing_a_monitor_failed_leaves_the_row_cancelled(
    db: Session, monkeypatch: pytest.MonkeyPatch, run_world: RunWorld
) -> None:
    project, backend_row = run_world
    run = _queued_run(db, project, backend_row)
    fake = _CancelsThenReports(
        [
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="exited", exit_code=143),
        ],
        run.id,
    )
    install_fake_backend(fake)

    await _execute(run)  # would raise WorkflowFailedError had the flow ended FAILED

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CANCELLED
    assert row.status_reason is None
    assert row.exit_code is None


async def test_duration_timeout_by_another_writer_stops_the_job_and_keeps_its_reason(
    db: Session, monkeypatch: pytest.MonkeyPatch, run_world: RunWorld
) -> None:
    project, backend_row = run_world
    run = _queued_run(db, project, backend_row)

    class _TimesOut(FakeComputeBackend):
        done = False

        async def status(self, job_id: str, workdir: str) -> JobStatusResponse:
            if not self.done:
                self.done = True
                with new_session() as other:
                    row = other.get(Run, run.id)
                    row.status = RunStatus.FAILED
                    row.status_reason = REASON_TIMED_OUT
                    other.commit()
            return await super().status(job_id, workdir)

    fake = _TimesOut(
        [
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="exited", exit_code=143),
        ],
        shares_storage=False,
    )
    install_fake_backend(fake)

    # The row settled FAILED, so the job body raises with it.
    with pytest.raises(run_job.WorkflowFailedError):
        await _execute(run)

    assert fake.cancelled == [str(run.id)]
    assert fake.deliveries
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.status_reason == REASON_TIMED_OUT


async def test_monitor_gives_up_waiting_for_exit_after_the_settled_timeout(
    db: Session, monkeypatch: pytest.MonkeyPatch, run_world: RunWorld
) -> None:
    project, backend_row = run_world
    run = _queued_run(db, project, backend_row)
    # Never reports `exited`, even after the stop.
    fake = _CancelsThenReports([JobStatusResponse(job_id="x", state="running")], run.id)
    install_fake_backend(fake)

    await _execute(run, fast_timing(settled_exit_timeout=0.2, monitor_interval=0.05))

    assert fake.cancelled == [str(run.id)]
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.CANCELLED


async def test_monitor_returns_at_the_settled_deadline_despite_transient_errors(
    db: Session, monkeypatch: pytest.MonkeyPatch, run_world: RunWorld
) -> None:
    project, backend_row = run_world
    run = _queued_run(db, project, backend_row)
    # After the settled-elsewhere stop, every poll errors transiently.
    fake = _CancelsThenReports(
        [
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="running"),
            *([UnavailableError("down")] * 200),
        ],
        run.id,
    )
    install_fake_backend(fake)

    # Returns at the deadline, not after the 120-error cap.
    await _execute(run, fast_timing(settled_exit_timeout=0.2, monitor_interval=0.05))

    assert fake.cancelled == [str(run.id)]
    assert fake._position < REAL.max_monitor_errors
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.CANCELLED


class _SettlesDuringCreate(FakeComputeBackend):
    """Cancels the row from a second session while `create` is in flight."""

    def __init__(
        self, statuses: list[JobStatusResponse | Exception], run_id: uuid.UUID
    ) -> None:
        super().__init__(statuses)
        self._run_id = run_id

    async def create(self, job_id: str, spec: object) -> tuple[JobStatusResponse, bool]:
        result = await super().create(job_id, spec)
        with new_session() as other:
            row = other.get(Run, self._run_id)
            row.status = RunStatus.CANCELLED
            row.completed_at = utcnow()
            other.commit()
        return result


async def test_row_settled_while_create_is_in_flight_cancels_the_created_job(
    db: Session, monkeypatch: pytest.MonkeyPatch, run_world: RunWorld
) -> None:
    project, backend_row = run_world
    run = _queued_run(db, project, backend_row)
    fake = _SettlesDuringCreate(
        [JobStatusResponse(job_id="x", state="running")], run.id
    )
    install_fake_backend(fake)

    await _execute(run)

    assert len(fake.created) == 1
    # Repeat cancels are idempotent by design, so only the job matters.
    assert set(fake.cancelled) == {str(run.id)}
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.CANCELLED


def test_stop_requested_reads_failing_count_as_not_requested(
    db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    run_id = uuid.uuid4()

    with _one_failed_status_read() as fail_next_read:
        fail_next_read()
        assert _launch._stop_requested(run_id) is None

    assert any(
        r.levelname == "WARNING" and r.exc_info and str(run_id) in r.getMessage()
        for r in caplog.records
    )


async def test_finalize_reconciles_the_outputs_while_running_and_before_the_terminal(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    sample_network: pypsa.Network,
    run_world: RunWorld,
) -> None:
    project, backend_row = run_world
    run = _queued_run(db, project, backend_row)
    root = project_dir(project)
    record = root / "results" / "study.record"
    # The project has no model, so no output of it counts as a result.
    check_by_study(db, project, "results/study.nc")

    class _WritesOutputs(FakeComputeBackend):
        async def status(self, job_id: str, workdir: str) -> JobStatusResponse:
            (root / "results").mkdir(exist_ok=True)
            sample_network.export_to_netcdf(root / "results" / "study.nc")
            return await super().status(job_id, workdir)

    fake = _WritesOutputs([JobStatusResponse(job_id="x", state="exited", exit_code=0)])
    install_fake_backend(fake)

    real = _transfers.reconcile
    seen: list[dict[str, object]] = []

    def _probe(proj: Project, **kwargs: object) -> None:
        with new_session() as peek:
            before = peek.get(Run, run.id).status
        real(proj, **kwargs)
        with new_session() as peek:
            after = peek.get(Run, run.id).status
        seen.append(
            {
                "before": before,
                "after": after,
                "run": kwargs["run"].id,
                "stamped": read_stamp(record),
            }
        )

    monkeypatch.setattr(_transfers, "reconcile", _probe)

    await _execute(run)

    assert len(seen) == 1
    assert seen[0]["before"] is RunStatus.RUNNING
    assert seen[0]["after"] is RunStatus.RUNNING
    assert seen[0]["run"] == run.id
    stamp = seen[0]["stamped"]
    assert stamp is not None
    assert stamp.run_id == str(run.id)
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.COMPLETED


async def test_failed_run_is_still_running_during_the_pull_and_settles_after(
    db: Session, monkeypatch: pytest.MonkeyPatch, run_world: RunWorld
) -> None:
    project, backend_row = run_world
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend(
        [
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="exited", exit_code=2),
        ],
        shares_storage=False,
    )
    install_fake_backend(fake)
    order: list[str] = []
    seen: list[dict[str, object]] = []

    def _on_delivery() -> None:
        order.append("delivery")
        _row_at_delivery(run.id, seen)

    fake.on_delivery = _on_delivery

    with pytest.raises(run_job.WorkflowFailedError):
        await _execute(run)

    assert order == ["delivery"]
    assert seen[0]["status"] is RunStatus.RUNNING
    assert seen[0]["completed_at"] is None
    assert seen[0]["job_open"] is True
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.exit_code == 2


async def test_launch_stamps_running_when_the_backend_creates_queued(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    backend_row = _backend(db)
    run = _queued_run(db, project, backend_row)
    fake = FakeComputeBackend([JobStatusResponse(job_id="x", state="queued")])
    spec = run_job.RunSpec(
        run_id=run.id,
        project_id=project.id,
        user_id=None,
        backend_id=backend_row.id,
        backend_name="b",
        workdir=Path("/tmp/does-not-matter"),
        in_place=False,
        workflow_url=WORKFLOW_URL,
        configfile=None,
        snakemake_args=None,
        keep=[],
        transfer=RunTransfer.IN_PLACE,
    )

    await run_job.launch(spec, fake, fast_timing())

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.RUNNING
    assert row.started_at is not None
