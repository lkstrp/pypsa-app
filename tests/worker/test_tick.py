"""Unit tests for the periodic tick, which reaps, sweeps and evaluates monitors.

``tick_once`` runs its phases each isolated in its own try/except.
``sweep_stuck_runs`` itself is covered by ``test_run_reconcile.py``.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from pypsa_app.backend.database import new_session
from pypsa_app.backend.jobs.nudge import MemoryJobNudge
from pypsa_app.backend.main import create_app
from pypsa_app.backend.models import (
    AgentMonitor,
    AgentSession,
    ComputeBackendRow,
    LedgerEntry,
    MonitorState,
    Run,
    RunStatus,
    utcnow,
)
from pypsa_app.backend.services.assistant import monitors as monitors_module
from pypsa_app.backend.services.assistant.session_log import MemorySessionLog
from pypsa_app.backend.services.metering.wallets import update_wallet
from pypsa_app.backend.services.runs.backend_sync import LOCAL_BACKEND_NAME
from pypsa_app.backend.settings import settings
from pypsa_app.worker import tick
from pypsa_app.worker.host import build_worker
from pypsa_app.worker.jobs import Runtime
from pypsa_app.worker.loop import Worker
from tests.support.agent import capture_opened_turns
from tests.support.jobs import drain_jobs
from tests.support.settings import settings_override
from tests.support.users import add_project, add_user
from tests.support.waiting import async_wait_for
from tests.support.worker import IdleWorker

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session


async def _ticks(
    n: int = 1,
    *,
    health: tick.TickHealth | None = None,
    phases: tick.TickPhases = tick.REAL_PHASES,
) -> None:
    """Run ``n`` ticks."""
    health = health if health is not None else tick.TickHealth()
    for _ in range(n):
        await tick.tick_once(
            health,
            log=MemorySessionLog(),
            phases=phases,
        )


# --- phase ordering and isolation --------------------------------------------


def _recording(calls: list[str], *failing: str) -> tick.TickPhases:
    """Phases that record their name in ``calls``, the ``failing`` ones then raise."""

    def record(name: str, result: object = None) -> object:
        calls.append(name)
        if name in failing:
            msg = f"boom-{name}"
            raise RuntimeError(msg)
        return result

    async def sweep() -> int:
        return record("sweep", 0)

    async def announce(log: object, session_id: uuid.UUID) -> None:
        raise AssertionError("no monitor fired")

    return tick.TickPhases(
        reap=lambda: record("reap"),
        sweep_stuck_runs=sweep,
        evaluate_armed=lambda: record("evaluate", set()),
        announce_monitors=announce,
        top_up_wallets=lambda: record("top_up"),
        store_gc=lambda: record("store_gc"),
        site_sweep=lambda: record("site_sweep"),
    )


@pytest.mark.parametrize(
    "failing",
    [
        (),
        ("reap",),
        ("sweep",),
        ("evaluate",),
        ("top_up",),
        ("sweep", "evaluate"),
    ],
    ids=lambda failing: "+".join(failing) or "none",
)
async def test_a_tick_runs_every_phase_in_order_and_counts_a_failure_once(
    failing: tuple[str, ...],
) -> None:
    calls: list[str] = []
    health = tick.TickHealth()

    await _ticks(health=health, phases=_recording(calls, *failing))

    # The paced phases are left to `run_paced`.
    assert calls == ["reap", "sweep", "evaluate", "top_up"]
    assert health.consecutive_failures == health.total_failures == bool(failing)
    assert health.passes == (not failing)


async def test_a_worker_sweeps_stuck_runs_with_runs_off(
    db: Session, tmp_path: Path
) -> None:
    """A run left on a backend that was removed from the file still settles."""
    backends = tmp_path / "backends.yaml"
    backends.write_text("backends: []\n")
    settings_override(
        mode="server",
        runs={"exec_runtime": "disabled", "backends_file": str(backends)},
    )
    assert settings.runs_enabled is False
    run = Run(
        id=uuid.uuid4(),
        project_id=add_project(db, add_user(db)).id,
        workflow="pypsa-eur",
        status=RunStatus.RUNNING,
        started_at=utcnow() - timedelta(seconds=settings.runs.max_duration + 60),
    )
    db.add(run)
    db.commit()
    run_id = run.id

    def fast(**kwargs: object) -> Worker:
        # Claims nothing, so the stop job of the settled run spawns no child.
        return Worker(**{**kwargs, "kinds": frozenset(), "tick_interval": 0.05})

    worker = build_worker(
        Runtime(log=MemorySessionLog(), exec=None),
        nudge=MemoryJobNudge(),
        factory=fast,
    )
    task = asyncio.create_task(worker.run())

    def _status() -> RunStatus | None:
        with new_session() as session:
            return session.scalar(select(Run.status).where(Run.id == run_id))

    try:
        await async_wait_for(lambda: _status() is RunStatus.FAILED or None, timeout=10)
    finally:
        worker.request_stop()
        await task


@pytest.mark.parametrize("failing", [(), ("store_gc",)], ids=["none", "store_gc"])
async def test_run_paced_runs_store_gc_then_site_sweep_past_a_failure(
    caplog: pytest.LogCaptureFixture, failing: tuple[str, ...]
) -> None:
    calls: list[str] = []

    await tick.run_paced(_recording(calls, *failing))

    assert calls == ["store_gc", "site_sweep"]
    assert ("Paced phase store gc failed" in caplog.text) is bool(failing)


# --- failure escalation -------------------------------------------------
#
# Each test drives tick_once directly with stub phases.


async def test_the_sixth_failing_tick_in_a_row_logs_an_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    phases = _recording([], "sweep")
    health = tick.TickHealth()

    with caplog.at_level(logging.WARNING, logger=tick.__name__):
        await _ticks(5, health=health, phases=phases)
        assert health.escalated is False
        await _ticks(health=health, phases=phases)

    assert health.escalated is True
    assert health.consecutive_failures == health.total_failures == 6
    assert health.last_failure_at is not None
    records = [r for r in caplog.records if r.name == tick.__name__]
    # One health log line per tick.
    assert [r.levelno for r in records] == [logging.WARNING] * 5 + [logging.ERROR]
    assert "6" in records[-1].getMessage()


async def test_tick_recovers_after_failures_resets_counter(
    db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    failures_before_recovery = 3
    calls = 0

    async def _fails_then_recovers() -> int:
        nonlocal calls
        calls += 1
        if calls <= failures_before_recovery:
            msg = "boom"
            raise RuntimeError(msg)
        return 0

    phases = replace(tick.REAL_PHASES, sweep_stuck_runs=_fails_then_recovers)
    health = tick.TickHealth()

    with caplog.at_level(logging.INFO, logger=tick.__name__):
        await _ticks(failures_before_recovery + 1, health=health, phases=phases)

    assert health.consecutive_failures == 0
    assert health.total_failures == failures_before_recovery
    assert health.passes == 1
    records = [r for r in caplog.records if r.name == tick.__name__]
    info_records = [r for r in records if r.levelno == logging.INFO]
    assert len(info_records) == 1
    assert str(failures_before_recovery) in info_records[0].getMessage()


# --- end-to-end: reconcile + monitor wake ------------------------------------


async def test_tick_settles_and_delivers_a_run_monitor(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tick that settles a linked run also evaluates its monitor, fires it and
    enqueues the wake job, which a drain then carries into the session.
    """
    user = add_user(db)
    project = add_project(db, user, name="p")

    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()

    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="pypsa-eur",
        status=RunStatus.RUNNING,
        started_at=utcnow() - timedelta(hours=2),
    )
    db.add(run)
    db.commit()
    settings_override(mode="server", runs={"max_duration": 60})
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        subject_id=run.id,
        name=run.workflow,
        message="watching",
    )

    turn_calls = capture_opened_turns(monkeypatch)

    await _ticks()
    assert drain_jobs(kinds=("wake",)) == 1

    assert len(turn_calls) == 1
    assert turn_calls[0].session_id == session.id
    with new_session() as fresh:
        fresh_monitor = fresh.get(AgentMonitor, monitor.id)
        assert fresh_monitor.state == MonitorState.FIRED
        assert fresh_monitor.delivered_message_id is not None
        row = fresh.get(Run, run.id)
        assert row.status == RunStatus.FAILED
        assert monitors_module.active_monitors(fresh, [session.id]) == {}


# --- lifespan wiring ---------------------------------------------------------


class TestLifespanInLocalMode:
    """create_app boots in local mode; server mode needs valkey for its rate limits."""

    @pytest.fixture
    def settings_overrides(self) -> dict[str, object]:
        return {"mode": "local"}

    def test_lifespan_runs_the_worker_and_exposes_its_state(
        self, engine_db: Session
    ) -> None:
        """create_app's lifespan runs the in-process worker as a task, stops it on
        shutdown, and syncs the configured backends into the DB.
        """

        real_app = create_app(worker_factory=IdleWorker, require_local_token=False)
        with TestClient(real_app):
            running = real_app.state.worker_task
            assert running is not None
            assert not running.done()

        assert running.done()
        assert real_app.state.worker_task is None
        assert isinstance(real_app.state.worker.tick_health, tick.TickHealth)
        assert isinstance(real_app.state.session_log, MemorySessionLog)
        assert [probe.name for probe in real_app.state.health_probes] == [
            "database",
            "cache",
            "worker",
            "exec_host",
            "local_executor",
            "reconcile",
            "settings",
        ]

        with new_session() as fresh:
            local_row = fresh.scalar(
                select(ComputeBackendRow).where(
                    ComputeBackendRow.name == LOCAL_BACKEND_NAME
                )
            )
        assert local_row is not None
        assert local_row.is_active is True
        assert local_row.type == "local"


# --- ReconcileProbe ----------------------------------------------------------


async def test_reconcile_probe_turns_unhealthy_after_three_consecutive_failures() -> (
    None
):
    health = tick.TickHealth()
    probe = tick.ReconcileProbe(lambda: health)

    assert probe.name == "reconcile"
    assert await probe.check() == {
        "status": "healthy",
        "detail": "passes=0 failures=0 consecutive=0",
    }

    health.consecutive_failures = health.total_failures = 2
    assert (await probe.check())["status"] == "healthy"

    health.consecutive_failures = health.total_failures = 3
    assert await probe.check() == {
        "status": "unhealthy",
        "detail": "passes=0 failures=3 consecutive=3",
    }

    health.consecutive_failures = 0
    health.passes = 1
    assert await probe.check() == {
        "status": "healthy",
        "detail": "passes=1 failures=3 consecutive=0",
    }


async def test_reconcile_probe_is_unhealthy_before_the_worker_exists() -> None:
    probe = tick.ReconcileProbe(lambda: None)

    assert await probe.check() == {
        "status": "unhealthy",
        "detail": "worker not started",
    }


async def test_the_tick_passes_the_log_to_the_evaluate_phase(db: Session) -> None:
    session_id = uuid.uuid4()
    seen: list[tuple[object, uuid.UUID]] = []

    async def _announce(log: object, sid: uuid.UUID) -> None:
        seen.append((log, sid))

    phases = replace(
        tick.REAL_PHASES,
        evaluate_armed=lambda: {session_id},
        announce_monitors=_announce,
    )
    log = MemorySessionLog()

    await tick.tick_once(
        tick.TickHealth(),
        log=log,
        phases=phases,
    )

    assert seen == [(log, session_id)]


# --- wallet top-up phase ------------------------------------------------------


def _wallet_due(db: Session, *, billing: bool) -> None:
    """A wallet with a credit whose month has never been topped up."""
    settings_override(mode="server", billing={"enabled": billing})
    user = add_user(db)
    update_wallet(db, user.id, {"monthly_credit": 5_000_000})


def _ledger_rows(db: Session) -> int:
    db.expire_all()
    return db.scalar(select(func.count()).select_from(LedgerEntry)) or 0


@pytest.mark.parametrize(("billing", "rows"), [(False, 0), (True, 1)])
def test_real_top_up_writes_the_month_only_with_billing_on(
    db: Session, *, billing: bool, rows: int
) -> None:
    _wallet_due(db, billing=billing)

    tick.top_up_wallets()

    assert _ledger_rows(db) == rows
