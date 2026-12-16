"""Tests for `services.runs.control`, where cancel flags a held run or settles an unheld
one.

`stop_job` is the best-effort follow-up.
"""

import logging
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import NotFoundError, UnavailableError
from pypsa_app.backend.jobs import claim_job
from pypsa_app.backend.models import (
    BackendType,
    BoardEntry,
    ComputeBackendRow,
    Project,
    Run,
    RunStatus,
)
from pypsa_app.backend.services.runs import control, dispatch, tokens
from pypsa_app.backend.services.runs.compute import resolve
from tests.support.callbacks import TaskQueue, record_callbacks
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend
from tests.support.settings import settings_override
from tests.support.users import editor_access


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    """Local mode, which has no postgres leg."""
    return {"mode": "local"}


def _local_run(db: Session, status: RunStatus = RunStatus.RUNNING) -> Run:
    """A run on a synced `local`-type backend row, with its job open and unclaimed."""
    project = Project(name="p")
    db.add(project)
    db.commit()

    backend = ComputeBackendRow(name="local", type=BackendType.LOCAL)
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
    jobs.enqueue(db, "run", run.id, group_key=f"project:{project.id}")
    db.commit()
    db.refresh(run)
    return run


def _load(run_id: uuid.UUID) -> Run:
    with new_session() as fresh:
        row = fresh.get(Run, run_id)
        assert row is not None
        fresh.expunge(row)
        return row


def _hold(db: Session, run: Run) -> None:
    """Claim the run's job under a fake instance, without executing it."""
    db.commit()
    with new_session() as claimer:
        job = claim_job(claimer, kinds=("run",), claimed_by=uuid.uuid4())
    assert job is not None
    assert job.ref_id == run.id


async def test_cancel_running_settles_the_row_and_stops_the_job_only(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert settings_module.settings.is_local is True
    fake = install_fake_backend(FakeComputeBackend())
    run = _local_run(db)
    run.callback_url = "https://example.invalid/hook"
    db.commit()

    outcome = control.cancel_run(db, editor_access(run.project), run)

    assert outcome is not None
    assert outcome.callback is not None
    row = _load(run.id)
    assert row.status == RunStatus.CANCELLED
    assert row.status_reason is None
    assert row.exit_code is None
    assert row.completed_at is not None
    assert fake.cancelled == []

    await control.stop_job(run.id)

    assert fake.cancelled == [str(run.id)]
    assert jobs.open_job(db, "run", run.id) is None


def test_cancel_queued_leaves_started_at_null(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_backend(FakeComputeBackend())
    run = _local_run(db)
    run.status = RunStatus.QUEUED
    db.commit()

    assert control.cancel_run(db, editor_access(run.project), run) is not None

    row = _load(run.id)
    assert row.status == RunStatus.CANCELLED
    assert row.started_at is None


async def test_cancel_queued_settles_the_row_and_stops_the_job(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install_fake_backend(FakeComputeBackend())
    run = _local_run(db)
    run.status = RunStatus.QUEUED
    db.commit()

    outcome = control.cancel_run(db, editor_access(run.project), run)

    assert outcome is not None
    await control.stop_job(run.id)
    assert fake.cancelled == [str(run.id)]
    assert _load(run.id).status == RunStatus.CANCELLED


def test_cancel_and_follow_up_schedules_nothing_when_the_transition_is_lost(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_backend(FakeComputeBackend())
    run = _local_run(db)
    with new_session() as other:
        row = other.get(Run, run.id)
        assert row is not None
        row.status = RunStatus.FAILED
        other.commit()
    scheduled: list[tuple[object, ...]] = []

    response = control.cancel_and_follow_up(
        db,
        editor_access(run.project),
        run,
        add_task=lambda *args, **kwargs: scheduled.append(args),
    )

    assert response.message == "Run already finished"
    assert scheduled == []


def test_cancel_and_follow_up_schedules_the_stop_after_a_won_cancel(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_backend(FakeComputeBackend())
    run = _local_run(db)
    scheduled: list[tuple[object, ...]] = []

    control.cancel_and_follow_up(
        db,
        editor_access(run.project),
        run,
        add_task=lambda *args, **kwargs: scheduled.append(args),
    )

    assert scheduled == [(control.stop_job, run.id)]


def test_cancel_loses_to_a_terminal_write_from_another_session(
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

    assert control.cancel_run(db, editor_access(run.project), run) is None

    row = _load(run.id)
    assert row.status == RunStatus.FAILED
    assert row.status_reason == "boom"
    assert fake.cancelled == []


async def test_delete_run_in_local_mode_fires_the_backend_delete(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install_fake_backend(FakeComputeBackend())
    run = _local_run(db)
    run_id = run.id

    await control.delete_run(
        db, editor_access(run.project), run, add_task=lambda *_a, **_k: None
    )

    assert fake.deleted == [str(run_id)]


class _FailingDelete(FakeComputeBackend):
    """A backend whose `delete` raises `error` while it is set."""

    def __init__(self, error: Exception | None) -> None:
        super().__init__()
        self.error = error

    async def delete(self, job_id: str, workdir: str) -> None:
        if self.error is not None:
            raise self.error
        await super().delete(job_id, workdir)


async def test_delete_run_keeps_the_row_when_the_backend_delete_fails(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install_fake_backend(_FailingDelete(RuntimeError("cluster down")))
    recorder = record_callbacks()
    run = _local_run(db)
    run.callback_url = "https://example.invalid/hook"
    db.commit()
    run_id = run.id
    queue = TaskQueue()

    with pytest.raises(UnavailableError):
        await control.delete_run(
            db, editor_access(run.project), run, add_task=queue.add_task
        )

    assert _load(run_id).status == RunStatus.CANCELLED
    assert [pending.payload for pending in recorder.awaited] == [
        {"run_id": str(run_id), "status": "CANCELLED"}
    ]

    fake.error = None
    await control.delete_run(
        db, editor_access(run.project), run, add_task=queue.add_task
    )
    await queue.run()

    assert fake.deleted == [str(run_id)]
    assert db.get(Run, run_id) is None
    assert recorder.sent == []


async def test_delete_run_counts_a_job_already_gone_as_removed(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_backend(_FailingDelete(NotFoundError("no such job")))
    run = _local_run(db)
    run_id = run.id

    await control.delete_run(
        db, editor_access(run.project), run, add_task=lambda *_a, **_k: None
    )

    assert db.get(Run, run_id) is None


async def test_release_run_goes_ahead_when_the_backend_delete_fails(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_backend(_FailingDelete(RuntimeError("cluster down")))
    run = _local_run(db)

    await control.release_run(db, run, add_task=lambda *_a, **_k: None)

    assert _load(run.id).status == RunStatus.CANCELLED


async def test_delete_run_settles_an_active_run_cancelled_and_closes_its_job(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_backend(FakeComputeBackend())
    run = _local_run(db)
    run_id = run.id

    await control.delete_run(
        db, editor_access(run.project), run, add_task=lambda *_a, **_k: None
    )

    assert db.get(Run, run_id) is None
    assert jobs.open_job(db, "run", run_id) is None


async def test_release_run_settles_an_active_run_and_leaves_the_row(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install_fake_backend(FakeComputeBackend())
    run = _local_run(db)
    run_id = run.id

    await control.release_run(db, run, add_task=lambda *_a, **_k: None)

    assert fake.deleted == [str(run_id)]
    row = db.get(Run, run_id)
    assert row is not None
    assert row.status == RunStatus.CANCELLED


async def test_delete_run_sends_the_cancelled_callback_of_an_active_run(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_backend(FakeComputeBackend())
    recorder = record_callbacks()
    run = _local_run(db)
    run.callback_url = "https://example.invalid/hook"
    db.commit()
    run_id = run.id
    queue = TaskQueue()

    await control.delete_run(
        db, editor_access(run.project), run, add_task=queue.add_task
    )
    await queue.run()

    assert [pending.payload for pending in recorder.sent] == [
        {"run_id": str(run_id), "status": "CANCELLED"}
    ]


async def test_release_run_leaves_a_terminal_run_as_it_was(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_backend(FakeComputeBackend())
    run = _local_run(db, RunStatus.FAILED)
    run.status_reason = "boom"
    assert jobs.mark_done(db, "run", run.id)
    db.commit()

    await control.release_run(db, run, add_task=lambda *_a, **_k: None)

    row = _load(run.id)
    assert row.status == RunStatus.FAILED
    assert row.status_reason == "boom"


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

    await control.release_run(db, run, add_task=lambda *_a, **_k: None)

    row = _load(run.id)
    assert row.status == RunStatus.FAILED
    assert row.status_reason == "boom"


async def test_delete_of_a_terminal_run_sends_no_callback(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_backend(FakeComputeBackend())
    recorder = record_callbacks()
    run = _local_run(db, RunStatus.COMPLETED)
    run.callback_url = "https://example.invalid/hook"
    assert jobs.mark_done(db, "run", run.id)
    db.commit()
    queue = TaskQueue()

    await control.delete_run(
        db, editor_access(run.project), run, add_task=queue.add_task
    )
    await queue.run()

    assert recorder.sent == []


async def test_delete_that_loses_the_settle_race_sends_no_callback(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_backend(FakeComputeBackend())
    recorder = record_callbacks()
    run = _local_run(db)
    run.callback_url = "https://example.invalid/hook"
    db.commit()
    with new_session() as other:
        row = other.get(Run, run.id)
        assert row is not None
        row.status = RunStatus.FAILED
        other.commit()
    queue = TaskQueue()

    await control.delete_run(
        db, editor_access(run.project), run, add_task=queue.add_task
    )
    await queue.run()

    assert recorder.sent == []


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


def test_cancel_of_an_unclaimed_queued_run_settles_it_and_schedules_the_stop(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_backend(FakeComputeBackend())
    run = _local_run(db, RunStatus.QUEUED)
    run.callback_url = "https://example.invalid/hook"
    db.commit()
    scheduled: list[tuple[object, ...]] = []

    response = control.cancel_and_follow_up(
        db,
        editor_access(run.project),
        run,
        add_task=lambda *args, **kwargs: scheduled.append(args),
    )

    assert response.message == "Run cancelled"
    assert _load(run.id).status == RunStatus.CANCELLED
    assert jobs.open_job(db, "run", run.id) is None
    assert [task[0] for task in scheduled] == [
        control.stop_job,
        control.send_pending,
    ]


def test_cancel_of_a_held_run_only_flags_the_job(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install_fake_backend(FakeComputeBackend())
    run = _local_run(db)
    run.callback_url = "https://example.invalid/hook"
    db.commit()
    _hold(db, run)
    scheduled: list[tuple[object, ...]] = []

    response = control.cancel_and_follow_up(
        db,
        editor_access(run.project),
        run,
        add_task=lambda *args, **kwargs: scheduled.append(args),
    )

    assert response.message == "Run cancellation requested"
    assert scheduled == []
    assert fake.cancelled == []
    assert _load(run.id).status == RunStatus.RUNNING
    job = jobs.open_job(db, "run", run.id)
    assert job is not None
    assert job.cancel_requested is True
    outcome = control.cancel_run(db, editor_access(run.project), run)
    assert outcome == control.CancelOutcome(None, settled=False)


def test_cancel_of_a_run_with_an_expired_lease_settles_it(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_backend(FakeComputeBackend())
    run = _local_run(db)
    _hold(db, run)
    job = jobs.open_job(db, "run", run.id)
    assert job is not None
    job.lease_until = job.created_at
    db.commit()

    outcome = control.cancel_run(db, editor_access(run.project), run)

    assert outcome is not None
    assert outcome.settled is True
    assert _load(run.id).status == RunStatus.CANCELLED


def test_cancel_of_a_terminal_run_is_a_no_op(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install_fake_backend(FakeComputeBackend())
    run = _local_run(db, RunStatus.COMPLETED)
    assert jobs.mark_done(db, "run", run.id)
    db.commit()
    scheduled: list[tuple[object, ...]] = []

    response = control.cancel_and_follow_up(
        db,
        editor_access(run.project),
        run,
        add_task=lambda *args, **kwargs: scheduled.append(args),
    )

    assert response.message == "Run already finished"
    assert scheduled == []
    assert fake.cancelled == []
    assert _load(run.id).status == RunStatus.COMPLETED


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
        for kind in ("run", "compare"):
            db.add(
                BoardEntry(
                    project_id=target.project_id,
                    scope_kind=kind,
                    scope_id=str(target.id),
                    position=0,
                    origin="asked",
                    definition={"source": "grid", "query": {}, "files": ["a.csv"]},
                )
            )
    db.commit()
    kept = str(other.id)

    await control.delete_run(
        db, editor_access(run.project), run, add_task=lambda *_a, **_k: None
    )

    db.expire_all()
    assert sorted(
        (r.scope_kind, r.scope_id) for r in db.scalars(select(BoardEntry))
    ) == [("compare", kept), ("run", kept)]


async def test_delete_run_revokes_the_store_token_of_a_retained_run(
    db: Session,
) -> None:
    install_fake_backend(_FailingDelete(RuntimeError("cluster down")))
    run = _local_run(db)
    token = tokens.mint_run_token(db, run.id)
    run.published = False
    db.commit()

    with pytest.raises(UnavailableError):
        await control.delete_run(
            db, editor_access(run.project), run, add_task=lambda *_a, **_k: None
        )

    with new_session() as fresh:
        assert fresh.get(Run, run.id) is not None
        assert tokens.resolve_run_token(fresh, token, now=datetime.now(UTC)) is None


async def test_delete_run_refuses_when_the_backend_lookup_fails(
    db: Session,
) -> None:
    def _broken(_row: ComputeBackendRow) -> FakeComputeBackend:
        raise OSError("backends file unreadable")

    resolve.resolver.install(_broken)
    run = _local_run(db)
    run_id = run.id

    with pytest.raises(UnavailableError):
        await control.delete_run(
            db, editor_access(run.project), run, add_task=lambda *_a, **_k: None
        )

    assert _load(run_id).status == RunStatus.CANCELLED


async def test_delete_run_skips_a_retired_backend(db: Session) -> None:
    run = _local_run(db)
    run.backend.is_active = False
    db.commit()
    run_id = run.id

    await control.delete_run(
        db, editor_access(run.project), run, add_task=lambda *_a, **_k: None
    )

    assert db.get(Run, run_id) is None


async def test_delete_run_refuses_when_the_backends_file_is_malformed(
    db: Session,
) -> None:
    def _malformed(_row: ComputeBackendRow) -> FakeComputeBackend:
        raise ValueError("backends file: malformed entry")

    resolve.resolver.install(_malformed)
    run = _local_run(db)
    run_id = run.id

    with pytest.raises(UnavailableError):
        await control.delete_run(
            db, editor_access(run.project), run, add_task=lambda *_a, **_k: None
        )

    assert db.get(Run, run_id) is not None


async def test_a_failed_delete_releases_the_session_before_the_callback(
    db: Session,
) -> None:
    install_fake_backend(_FailingDelete(RuntimeError("cluster down")))
    recorder = record_callbacks()
    open_during_send: list[bool] = []

    async def _send(pending: object) -> None:
        open_during_send.append(db.in_transaction())

    recorder.send_async = _send  # type: ignore[method-assign]
    run = _local_run(db)
    run.callback_url = "https://example.invalid/hook"
    db.commit()

    with pytest.raises(UnavailableError):
        await control.delete_run(
            db, editor_access(run.project), run, add_task=lambda *_a, **_k: None
        )

    assert open_during_send == [False]


async def test_a_failed_delete_does_not_leave_the_project_blocked(
    db: Session,
) -> None:
    install_fake_backend(_FailingDelete(RuntimeError("cluster down")))
    run = _local_run(db)
    run.published = False
    db.commit()

    with pytest.raises(UnavailableError):
        await control.delete_run(
            db, editor_access(run.project), run, add_task=lambda *_a, **_k: None
        )

    db.expire_all()
    assert run.published is None
    dispatch.refuse_unpublished(db, run.project)


async def test_a_worker_mint_after_a_failed_delete_restores_no_grant(
    db: Session,
) -> None:
    install_fake_backend(_FailingDelete(RuntimeError("cluster down")))
    run = _local_run(db)
    run_id = run.id
    token = tokens.mint_run_token(db, run_id)
    db.commit()

    with pytest.raises(UnavailableError):
        await control.delete_run(
            db, editor_access(run.project), run, add_task=lambda *_a, **_k: None
        )

    # A worker past its `_stop_requested` check mints afterwards.
    with new_session() as worker, pytest.raises(tokens.RunSettledError):
        tokens.mint_run_token(worker, run_id)
    with new_session() as fresh:
        assert tokens.resolve_run_token(fresh, token, now=datetime.now(UTC)) is None
        assert fresh.get_one(Run, run_id).store_token_hash is None
