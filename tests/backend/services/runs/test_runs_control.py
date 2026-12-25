"""Tests for `services.runs.control`, where cancel flags a held run or settles an unheld
one.

`stop_job` is the best-effort follow-up.
"""

import asyncio
import logging
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.database import db_now, new_session
from pypsa_app.backend.errors import NotFoundError, UnavailableError
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.jobs.queue import claim_job
from pypsa_app.backend.models import (
    BoardEntry,
    ComputeBackendRow,
    Job,
    Project,
    Run,
    RunStatus,
)
from pypsa_app.backend.services.runs import control, tokens
from pypsa_app.backend.services.runs.compute import resolve
from pypsa_app.worker.jobs import CARRIER
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend
from tests.support.jobs import (
    assert_no_archive_log,
    assert_one_archive_log,
    drain_jobs,
)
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


async def test_cancel_running_settles_the_row_and_stops_the_job_only(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert settings_module.settings.is_local is True
    fake = install_fake_backend(FakeComputeBackend())
    run = _local_run(db)
    db.commit()

    outcome = control.cancel_run(db, editor_access(run.project), run)

    assert outcome is not None
    row = _load(run.id)
    assert row.status == RunStatus.CANCELLED
    assert row.status_reason is None
    assert row.exit_code is None
    assert row.completed_at is not None
    assert fake.cancelled == []

    await control.stop_job(run.id)

    assert fake.cancelled == [str(run.id)]
    assert queue.open_job(db, "run", run.id) is None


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
    row = _load(run.id)
    assert row.status == RunStatus.CANCELLED
    assert row.started_at is None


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

    response = control.cancel_and_follow_up(db, editor_access(run.project), run)

    assert response.message == "Run already finished"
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
    assert _open_stops(run.id) == []


async def test_delete_run_in_local_mode_fires_the_backend_delete(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install_fake_backend(FakeComputeBackend())
    run = _local_run(db)
    run_id = run.id

    await control.delete_run(db, editor_access(run.project), run)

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
    run = _local_run(db)
    db.commit()
    run_id = run.id

    with pytest.raises(UnavailableError):
        await control.delete_run(db, editor_access(run.project), run)

    assert _load(run_id).status == RunStatus.CANCELLED

    fake.error = None
    await control.delete_run(db, editor_access(run.project), run)

    assert fake.deleted == [str(run_id)]
    assert db.get(Run, run_id) is None


async def test_delete_run_counts_a_job_already_gone_as_removed(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_backend(_FailingDelete(NotFoundError("no such job")))
    run = _local_run(db)
    run_id = run.id

    await control.delete_run(db, editor_access(run.project), run)

    assert db.get(Run, run_id) is None


async def test_release_run_goes_ahead_when_the_backend_delete_fails(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_backend(_FailingDelete(RuntimeError("cluster down")))
    run = _local_run(db)

    await control.release_run(db, run)

    assert _load(run.id).status == RunStatus.CANCELLED


async def _drain_stops() -> int:
    """Drain the stops once their delay has passed.

    Off the event loop, since the stop entry calls `asyncio.run`.
    """
    with new_session() as fresh:
        fresh.execute(update(Job).where(Job.kind == "stop").values(run_after=db_now()))
        fresh.commit()
    return await asyncio.to_thread(drain_jobs, kinds=("stop",))


async def test_the_stop_is_not_claimable_while_the_inline_delete_runs(
    db: Session,
) -> None:
    claimed: list[Job | None] = []

    class _ClaimingDelete(FakeComputeBackend):
        async def delete(self, job_id: str, workdir: str) -> None:
            with new_session() as claimer:
                claimed.append(
                    claim_job(claimer, kinds=("stop",), claimed_by=uuid.uuid4())
                )
            await super().delete(job_id, workdir)

    install_fake_backend(_ClaimingDelete())
    run = _local_run(db)

    await control.delete_run(db, editor_access(run.project), run)

    assert claimed == [None]


async def test_delete_run_hands_the_job_to_a_stop_when_the_backend_delete_fails(
    db: Session,
) -> None:
    fake = install_fake_backend(_FailingDelete(RuntimeError("cluster down")))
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
    fake = install_fake_backend(_FailingDelete(RuntimeError("cluster down")))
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


async def test_delete_run_settles_an_active_run_cancelled_and_closes_its_job(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_backend(FakeComputeBackend())
    run = _local_run(db)
    run_id = run.id

    await control.delete_run(db, editor_access(run.project), run)

    assert db.get(Run, run_id) is None
    assert queue.open_job(db, "run", run_id) is None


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


async def test_release_run_leaves_a_terminal_run_as_it_was(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_backend(FakeComputeBackend())
    run = _local_run(db, RunStatus.FAILED)
    run.status_reason = "boom"
    assert queue.mark_done(db, "run", run.id)
    db.commit()

    await control.release_run(db, run)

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
def test_cancel_of_an_unclaimed_run_settles_it_and_enqueues_the_stop(
    db: Session, monkeypatch: pytest.MonkeyPatch, status: RunStatus
) -> None:
    install_fake_backend(FakeComputeBackend())
    run = _local_run(db, status)
    db.commit()

    response = control.cancel_and_follow_up(db, editor_access(run.project), run)

    assert response.message == "Run cancelled"
    assert _load(run.id).status == RunStatus.CANCELLED
    assert queue.open_job(db, "run", run.id) is None
    _assert_one_open_stop(run.id)
    assert_one_archive_log(run.id)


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


def test_cancel_of_a_terminal_run_is_a_no_op(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = install_fake_backend(FakeComputeBackend())
    run = _local_run(db, RunStatus.COMPLETED)
    assert queue.mark_done(db, "run", run.id)
    db.commit()

    response = control.cancel_and_follow_up(db, editor_access(run.project), run)

    assert response.message == "Run already finished"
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
    install_fake_backend(_FailingDelete(RuntimeError("cluster down")))
    run = _local_run(db)
    token = tokens.mint_run_token(db, run.id)
    run.published = False
    db.commit()

    with pytest.raises(UnavailableError):
        await control.delete_run(db, editor_access(run.project), run)

    with new_session() as fresh:
        assert fresh.get(Run, run.id) is not None
        assert tokens.resolve_run_token(fresh, token, now=datetime.now(UTC)) is None
