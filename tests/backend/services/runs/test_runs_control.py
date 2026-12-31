"""Tests for `services.runs.control`, where cancel flags a held run or settles an unheld
one.

`stop_job` is the best-effort follow-up.
"""

import asyncio
import logging
import threading
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event, select, text, update
from sqlalchemy.orm import Session

from pypsa_app.backend.database import db_now, new_session
from pypsa_app.backend.errors import NotFoundError, UnavailableError
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.jobs.queue import claim_job
from pypsa_app.backend.models import (
    BoardEntry,
    ComputeBackendRow,
    Job,
    LedgerEntry,
    Project,
    Run,
    RunDelivery,
    RunStatus,
)
from pypsa_app.backend.services.runs import control, tokens
from pypsa_app.backend.services.runs.compute import resolve
from pypsa_app.worker.jobs import CARRIER
from tests.support.fakes.compute import (
    FakeComputeBackend,
    install_fake_backend,
    usage_answer,
)
from tests.support.jobs import (
    assert_no_archive_log,
    assert_one_archive_log,
    drain_jobs,
)
from tests.support.settings import settings_override
from tests.support.users import add_user, editor_access


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    """Local mode, which has no postgres leg."""
    return {"mode": "local"}


def _local_run(db: Session, status: RunStatus = RunStatus.RUNNING) -> Run:
    """A run on a synced `local`-type backend row, with its job open and unclaimed."""
    project = Project(name="p")
    db.add(project)
    db.commit()

    backend = ComputeBackendRow(name="local", type="local")
    db.add(backend)
    db.commit()

    run = Run(
        id=uuid.uuid4(),
        backend_id=backend.id,
        project_id=project.id,
        workflow="https://example.invalid/wf",
        status=status,
    )
    db.add(run)
    queue.enqueue(db, "run", run.id, group_key=f"project:{project.id}")
    db.commit()
    db.refresh(run)
    return run


def _load(run_id: uuid.UUID) -> Run:
    with new_session() as fresh:
        row = fresh.get(Run, run_id)
        assert row is not None
        fresh.expunge(row)
        return row


def _open_stops(run_id: uuid.UUID) -> list[Job]:
    """The committed open `stop` jobs of the run."""
    with new_session() as fresh:
        jobs = list(
            fresh.scalars(
                select(Job).where(
                    Job.kind == "stop", Job.ref_id == run_id, Job.done_at.is_(None)
                )
            )
        )
        fresh.expunge_all()
        return jobs


def _assert_one_open_stop(run_id: uuid.UUID) -> None:
    (stop,) = _open_stops(run_id)
    assert stop.group_key == f"run:{run_id}"
    assert CARRIER["stop"] == "io"


def _hold(db: Session, run: Run) -> None:
    """Claim the run's job under a fake instance, without executing it."""
    db.commit()
    with new_session() as claimer:
        job = claim_job(claimer, kinds=("run",), claimed_by=uuid.uuid4())
    assert job is not None
    assert job.ref_id == run.id


def test_cancel_and_follow_up_schedules_nothing_when_the_transition_is_lost(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install_fake_backend(FakeComputeBackend())
    run = _local_run(db)
    with new_session() as other:
        row = other.get(Run, run.id)
        assert row is not None
        row.status = RunStatus.FAILED
        row.status_reason = "boom"
        other.commit()

    response = control.cancel_and_follow_up(db, editor_access(run.project), run)

    assert response.message == "Run already finished"
    row = _load(run.id)
    assert (row.status, row.status_reason) == (RunStatus.FAILED, "boom")
    assert fake.cancelled == []
    assert _open_stops(run.id) == []
    assert_no_archive_log(run.id)


def test_a_repeated_cancel_keeps_one_open_stop(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_backend(FakeComputeBackend())
    run = _local_run(db)
    access = editor_access(run.project)
    assert control.cancel_run(db, access, run) is not None
    with new_session() as other:
        row = other.get(Run, run.id)
        assert row is not None
        row.status = RunStatus.RUNNING
        other.commit()
    db.expire_all()

    assert control.cancel_run(db, access, run) is not None
    assert control.cancel_run(db, access, run) is None

    _assert_one_open_stop(run.id)


async def test_delete_run_keeps_the_row_when_the_backend_delete_fails(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install_fake_backend(
        FakeComputeBackend(delete_error=RuntimeError("cluster down"))
    )
    run = _local_run(db)
    db.commit()
    run_id, project_id = run.id, run.project_id

    with pytest.raises(UnavailableError):
        await control.delete_run(db, editor_access(run.project), run)

    assert _load(run_id).status == RunStatus.CANCELLED

    fake.delete_error = None
    await control.delete_run(db, editor_access(run.project), run)

    assert fake.deleted == [str(run_id)]
    assert set(fake.resolved_for) == {project_id}
    assert db.get(Run, run_id) is None


async def test_delete_run_counts_a_job_already_gone_as_removed(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_backend(FakeComputeBackend(delete_error=NotFoundError("no such job")))
    run = _local_run(db)
    run_id = run.id

    await control.delete_run(db, editor_access(run.project), run)

    assert db.get(Run, run_id) is None


async def test_release_run_goes_ahead_when_the_backend_delete_fails(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_backend(FakeComputeBackend(delete_error=RuntimeError("cluster down")))
    run = _local_run(db)

    await control.release_run(db, run)

    assert _load(run.id).status == RunStatus.CANCELLED


def _pass_the_stop_delay() -> None:
    with new_session() as fresh:
        fresh.execute(update(Job).where(Job.kind == "stop").values(run_after=db_now()))
        fresh.commit()


async def _drain_stops() -> int:
    """Drain the stops once their delay has passed.

    Off the event loop, since the stop entry calls `asyncio.run`.
    """
    _pass_the_stop_delay()
    return await asyncio.to_thread(drain_jobs, kinds=("stop",))


@pytest.mark.parametrize("path", ["delete", "release"])
async def test_the_stop_is_not_claimable_while_the_inline_delete_runs(
    db: Session, path: str
) -> None:
    """Even when the sampling before it outlasted the stop's first delay."""
    claimed: list[Job | None] = []

    class _ClaimingDelete(FakeComputeBackend):
        async def delete(self, job_id: str, workdir: str) -> None:
            with new_session() as claimer:
                claimed.append(
                    claim_job(claimer, kinds=("stop",), claimed_by=uuid.uuid4())
                )
            await super().delete(job_id, workdir)

    fake = install_fake_backend(_ClaimingDelete(usage_samples=[usage_answer(30)]))
    fake.on_usage = lambda _final: _pass_the_stop_delay()
    run = _billed_run(db)

    if path == "delete":
        await control.delete_run(db, editor_access(run.project), run)
    else:
        await control.settle_and_sample(db, run)
        await control.release_run(db, run)

    assert claimed == [None]


async def test_delete_run_hands_the_job_to_a_stop_when_the_backend_delete_fails(
    db: Session,
) -> None:
    fake = install_fake_backend(
        FakeComputeBackend(delete_error=RuntimeError("cluster down"))
    )
    run = _local_run(db)

    with pytest.raises(UnavailableError):
        await control.delete_run(db, editor_access(run.project), run)

    _assert_one_open_stop(run.id)
    assert await _drain_stops() == 1
    assert fake.cancelled == [str(run.id)]
    assert _open_stops(run.id) == []


async def test_release_run_hands_the_job_to_a_stop_when_the_backend_delete_fails(
    db: Session,
) -> None:
    fake = install_fake_backend(
        FakeComputeBackend(delete_error=RuntimeError("cluster down"))
    )
    run = _local_run(db)

    await control.release_run(db, run)

    _assert_one_open_stop(run.id)
    assert await _drain_stops() == 1
    assert fake.cancelled == [str(run.id)]
    assert _open_stops(run.id) == []


async def test_a_successful_delete_run_leaves_no_open_stop_after_a_drain(
    db: Session,
) -> None:
    fake = install_fake_backend(FakeComputeBackend())
    run = _local_run(db)
    run_id = run.id

    await control.delete_run(db, editor_access(run.project), run)

    assert await _drain_stops() == 1
    assert fake.cancelled == []
    assert _open_stops(run_id) == []


async def test_release_run_settles_an_active_run_and_leaves_the_row(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install_fake_backend(FakeComputeBackend())
    run = _local_run(db)
    run_id = run.id

    await control.release_run(db, run)

    assert fake.deleted == [str(run_id)]
    row = db.get(Run, run_id)
    assert row is not None
    assert row.status == RunStatus.CANCELLED


async def test_release_run_loses_to_a_terminal_write_from_another_session(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_backend(FakeComputeBackend())
    run = _local_run(db)
    with new_session() as other:
        row = other.get(Run, run.id)
        assert row is not None
        row.status = RunStatus.FAILED
        row.status_reason = "boom"
        other.commit()

    await control.release_run(db, run)

    row = _load(run.id)
    assert row.status == RunStatus.FAILED
    assert row.status_reason == "boom"


async def test_stop_job_asks_the_backend_in_server_mode(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install_fake_backend(FakeComputeBackend())
    run = _local_run(db)
    settings_override(mode="server")

    await control.stop_job(run.id)

    assert fake.cancelled == [str(run.id)]


async def test_stop_job_swallows_a_backend_exception(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install_fake_backend(FakeComputeBackend())
    run = _local_run(db)

    async def _boom(job_id: str, workdir: str) -> None:
        msg = "cluster unreachable"
        raise RuntimeError(msg)

    monkeypatch.setattr(fake, "cancel", _boom)

    await control.stop_job(run.id)


async def test_stop_job_on_a_vanished_job_returns_quietly(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = install_fake_backend(FakeComputeBackend())
    run = _local_run(db)

    async def _gone(job_id: str, workdir: str) -> None:
        raise NotFoundError(job_id)

    monkeypatch.setattr(fake, "cancel", _gone)

    with caplog.at_level(logging.DEBUG, logger=control.logger.name):
        await control.stop_job(run.id)

    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


@pytest.mark.parametrize("status", [RunStatus.QUEUED, RunStatus.RUNNING])
async def test_cancel_of_an_unclaimed_run_settles_it_and_enqueues_the_stop(
    db: Session, monkeypatch: pytest.MonkeyPatch, status: RunStatus
) -> None:
    fake = install_fake_backend(FakeComputeBackend())
    run = _local_run(db, status)
    db.commit()

    response = control.cancel_and_follow_up(db, editor_access(run.project), run)

    assert response.message == "Run cancelled"
    row = _load(run.id)
    assert row.status == RunStatus.CANCELLED
    assert (row.status_reason, row.exit_code, row.started_at) == (None, None, None)
    assert row.completed_at is not None
    assert queue.open_job(db, "run", run.id) is None
    _assert_one_open_stop(run.id)
    assert_one_archive_log(run.id)
    # Only the stop reaches the backend.
    assert fake.cancelled == []
    await control.stop_job(run.id)
    assert fake.cancelled == [str(run.id)]


def test_cancel_of_a_held_run_only_flags_the_job(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install_fake_backend(FakeComputeBackend())
    run = _local_run(db)
    db.commit()
    _hold(db, run)

    response = control.cancel_and_follow_up(db, editor_access(run.project), run)

    assert response.message == "Run cancellation requested"
    assert fake.cancelled == []
    assert _load(run.id).status == RunStatus.RUNNING
    job = queue.open_job(db, "run", run.id)
    assert job is not None
    assert job.cancel_requested is True
    assert _open_stops(run.id) == []
    assert_no_archive_log(run.id)
    outcome = control.cancel_run(db, editor_access(run.project), run)
    assert outcome == control.CancelOutcome(settled=False)


def test_cancel_of_a_run_with_an_expired_lease_settles_it(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_backend(FakeComputeBackend())
    run = _local_run(db)
    _hold(db, run)
    job = queue.open_job(db, "run", run.id)
    assert job is not None
    job.lease_until = job.created_at
    db.commit()

    outcome = control.cancel_run(db, editor_access(run.project), run)

    assert outcome is not None
    assert outcome.settled is True
    assert _load(run.id).status == RunStatus.CANCELLED


async def test_stop_job_on_an_inactive_backend_row_is_a_logged_no_op(
    db: Session,
    caplog: pytest.LogCaptureFixture,
) -> None:
    run = _local_run(db)
    run.backend.is_active = False
    db.commit()

    fake = install_fake_backend(FakeComputeBackend())
    resolve.resolver.reset()

    with caplog.at_level(logging.DEBUG, logger=control.logger.name):
        await control.stop_job(run.id)

    assert fake.cancelled == []
    assert "Backend cancel failed" in caplog.text


async def test_stop_job_retired_reaches_the_backend_of_an_inactive_row(
    db: Session,
) -> None:
    run = _local_run(db)
    run.backend.is_active = False
    db.commit()
    fake = install_fake_backend(FakeComputeBackend())

    await control.stop_job(run.id, retired=True)

    assert fake.cancelled == [str(run.id)]


async def test_delete_run_deletes_its_board_rows_and_only_its_own(
    db: Session,
) -> None:
    install_fake_backend(FakeComputeBackend())
    run = _local_run(db)
    other = Run(
        id=uuid.uuid4(),
        project_id=run.project_id,
        workflow="wf",
        status=RunStatus.COMPLETED,
    )
    db.add(other)
    db.commit()
    for target in (run, other):
        db.add(
            BoardEntry(
                project_id=target.project_id,
                scope_kind="compare",
                scope_id=str(target.id),
                position=0,
                origin="asked",
            )
        )
    db.commit()
    kept = str(other.id)

    await control.delete_run(db, editor_access(run.project), run)

    db.expire_all()
    assert sorted(
        (r.scope_kind, r.scope_id) for r in db.scalars(select(BoardEntry))
    ) == [("compare", kept)]


async def test_delete_run_revokes_the_store_token_of_a_retained_run(
    db: Session,
) -> None:
    install_fake_backend(FakeComputeBackend(delete_error=RuntimeError("cluster down")))
    run = _local_run(db)
    token = tokens.mint_run_token(db, run.id)
    run.delivery = RunDelivery.PENDING
    db.commit()

    with pytest.raises(UnavailableError):
        await control.delete_run(db, editor_access(run.project), run)

    with new_session() as fresh:
        assert fresh.get(Run, run.id) is not None
        assert tokens.resolve_run_token(fresh, token, now=datetime.now(UTC)) is None


def _billed_run(
    db: Session,
    *,
    backend_type: str = "slurm-ssh",
    status: RunStatus = RunStatus.RUNNING,
    open_job: str | None = "run",
) -> Run:
    """A run with a paying user and at most the one open job `open_job`."""
    run = _local_run(db, status)
    run.backend.type = backend_type
    run.user_id = add_user(db).id
    if open_job != "run":
        queue.mark_done(db, "run", run.id)
    if open_job in ("meter", "stop"):
        queue.enqueue(db, open_job, run.id, group_key=f"run:{run.id}")
    db.commit()
    return run


def _billed(run_id: uuid.UUID) -> list[float]:
    """The committed ledger quantities of the run."""
    with new_session() as fresh:
        return [
            float(row.quantity)
            for row in fresh.scalars(
                select(LedgerEntry).where(LedgerEntry.source_id == str(run_id))
            )
        ]


def _drop_ledger() -> None:
    with new_session() as fresh:
        fresh.execute(text(f"DROP TABLE {LedgerEntry.__tablename__}"))
        fresh.commit()


async def test_deleting_a_running_vm_run_bills_its_span_up_to_the_delete(
    db: Session,
) -> None:
    install_fake_backend(FakeComputeBackend())
    run = _billed_run(db, backend_type="local")
    launched = datetime.now(UTC) - timedelta(seconds=100)
    run.vm_cpus, run.launched_at = 2, launched
    db.commit()
    run_id = run.id

    await control.delete_run(db, editor_access(run.project), run)

    longest = 2 * (datetime.now(UTC) - launched).total_seconds()
    (quantity,) = _billed(run_id)
    assert 200 <= quantity <= longest


async def test_deleting_a_running_slurm_run_bills_its_last_sample(db: Session) -> None:
    fake = install_fake_backend(FakeComputeBackend(usage_samples=[usage_answer(30)]))
    run = _billed_run(db)
    run_id = run.id

    await control.delete_run(db, editor_access(run.project), run)

    assert _billed(run_id) == [30]
    assert fake.events == ["usage-final", "delete"]
    assert db.get(Run, run_id) is None


async def test_a_delete_reads_the_backend_row_off_the_event_loop(db: Session) -> None:
    install_fake_backend(FakeComputeBackend(usage_samples=[usage_answer(30)]))
    run = _billed_run(db)
    access = editor_access(run.project)
    loop_thread = threading.get_ident()
    on_loop: list[str] = []

    def note(_conn, _cursor, statement: str, *_: object) -> None:
        reads = f"FROM {ComputeBackendRow.__tablename__}" in statement
        if reads and threading.get_ident() == loop_thread:
            on_loop.append(statement)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", note)
    try:
        await control.delete_run(db, access, run)
    finally:
        event.remove(engine, "before_cursor_execute", note)

    assert on_loop == []


async def test_deleting_a_finished_run_bills_its_pending_sample(db: Session) -> None:
    install_fake_backend(FakeComputeBackend(usage_samples=[usage_answer(30)]))
    run = _billed_run(db, status=RunStatus.COMPLETED, open_job="meter")
    run_id = run.id

    await control.delete_run(db, editor_access(run.project), run)

    assert _billed(run_id) == [30]


async def test_deleting_a_finished_run_without_an_open_job_asks_for_no_sample(
    db: Session,
) -> None:
    fake = install_fake_backend(FakeComputeBackend(usage_samples=[usage_answer(30)]))
    run = _billed_run(db, status=RunStatus.COMPLETED, open_job=None)

    await control.delete_run(db, editor_access(run.project), run)

    assert fake.events == ["delete"]


async def test_a_closed_run_is_deleted_when_the_backend_delete_fails(
    db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    install_fake_backend(FakeComputeBackend(delete_error=RuntimeError("cluster down")))
    run = _billed_run(db, status=RunStatus.COMPLETED, open_job=None)
    run_id = run.id

    await control.delete_run(db, editor_access(run.project), run)

    assert db.get(Run, run_id) is None
    (warning,) = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert str(run_id) in warning.getMessage()
    assert _open_stops(run_id) == []


@pytest.mark.parametrize(
    ("open_job", "delivery"),
    [
        ("stop", RunDelivery.NONE),
        ("meter", RunDelivery.NONE),
        (None, RunDelivery.PENDING),
    ],
    ids=["stop", "meter", "delivery"],
)
async def test_a_finished_run_that_is_not_closed_survives_a_failing_backend_delete(
    db: Session, open_job: str | None, delivery: RunDelivery
) -> None:
    install_fake_backend(
        FakeComputeBackend(
            usage_samples=[usage_answer(30)], delete_error=RuntimeError("cluster down")
        )
    )
    run = _billed_run(db, status=RunStatus.COMPLETED, open_job=open_job)
    run.delivery = delivery
    db.commit()
    run_id = run.id

    with pytest.raises(UnavailableError, match="could not remove the run's job"):
        await control.delete_run(db, editor_access(run.project), run)

    assert _load(run_id).status == RunStatus.COMPLETED


async def test_a_run_removed_by_an_overlapping_delete_counts_as_removed(
    db: Session,
) -> None:
    fake = install_fake_backend(FakeComputeBackend(usage_samples=[usage_answer(30)]))
    run = _billed_run(db)
    run_id = run.id

    def remove(_final: bool) -> None:  # noqa: FBT001 the hook is positional
        with new_session() as other:
            other.delete(other.get_one(Run, run_id))
            other.commit()

    fake.on_usage = remove

    response = await control.delete_run(db, editor_access(run.project), run)

    assert response.message == "Run removed"


async def test_a_failing_sample_refuses_the_delete_until_a_retry_bills_it(
    db: Session,
) -> None:
    fake = install_fake_backend(
        FakeComputeBackend(usage_samples=[RuntimeError("sacct down"), usage_answer(30)])
    )
    run = _billed_run(db)
    run_id = run.id
    access = editor_access(run.project)

    with pytest.raises(UnavailableError, match="final usage could not be recorded"):
        await control.delete_run(db, access, run)

    assert _load(run_id).status == RunStatus.CANCELLED
    _assert_one_open_stop(run_id)
    assert fake.deleted == []

    await control.delete_run(db, access, run)

    assert _billed(run_id) == [30]
    assert db.get(Run, run_id) is None


async def test_a_ledger_write_that_raises_refuses_the_delete(db: Session) -> None:
    fake = install_fake_backend(FakeComputeBackend(usage_samples=[usage_answer(30)]))
    run = _billed_run(db)
    run_id = run.id
    # Gone while the backend is asked, so the write after the answer raises.
    fake.on_usage = lambda _final: _drop_ledger()

    with pytest.raises(UnavailableError, match="final usage could not be recorded"):
        await control.delete_run(db, editor_access(run.project), run)

    assert _load(run_id).status == RunStatus.CANCELLED
    assert fake.deleted == []


async def test_a_force_delete_with_a_failing_sample_removes_the_row(
    db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    fake = install_fake_backend(
        FakeComputeBackend(usage_samples=[RuntimeError("sacct down")])
    )
    run = _billed_run(db)
    run_id = run.id

    await control.admin_delete_run(db, add_user(db, username="admin"), run)

    assert db.get(Run, run_id) is None
    assert fake.deleted == [str(run_id)]
    assert f"Removing run {run_id} with its final usage unrecorded" in caplog.text


@pytest.mark.parametrize("lost", ["inactive", "gone"])
async def test_a_slurm_run_on_a_lost_backend_can_be_deleted(
    db: Session, caplog: pytest.LogCaptureFixture, lost: str
) -> None:
    run = _billed_run(db)
    if lost == "inactive":
        run.backend.is_active = False
    else:
        run.backend_id = None
    db.commit()
    resolve.resolver.reset()
    run_id = run.id

    await control.delete_run(db, editor_access(run.project), run)

    assert db.get(Run, run_id) is None
    assert f"The final usage of run {run_id} is lost" in caplog.text


async def test_an_active_backend_that_does_not_resolve_refuses_the_delete(
    db: Session,
) -> None:
    run = _billed_run(db)
    run_id = run.id

    def broken(_row: ComputeBackendRow) -> FakeComputeBackend:
        msg = "backends.yaml: invalid YAML"
        raise UnavailableError(msg)

    resolve.resolver.install(broken)

    with pytest.raises(UnavailableError, match="final usage could not be recorded"):
        await control.delete_run(db, editor_access(run.project), run)

    _assert_one_open_stop(run_id)
    assert _load(run_id).status == RunStatus.CANCELLED
