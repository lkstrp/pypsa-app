"""The run monitor's compute meter, samples to ledger rows, polled and final."""

from __future__ import annotations

import asyncio
import json
import os
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import (
    LedgerEntry,
    Meter,
    Project,
    Run,
    RunStatus,
    RuntimeSetting,
)
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.metering import update_wallet
from pypsa_app.backend.services.metering.compute import record_run_samples
from pypsa_app.backend.services.runs.compute import BackendBusyError
from pypsa_app.backend.services.runs.compute.adapter import ComputeAdapter
from pypsa_app.backend.services.runs.status import REASON_BUDGET
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.worker.jobs.run import (
    WorkerStopping,
    WorkflowFailedError,
    execute_run,
    request_stop,
)
from runner import _control as control
from runner._models import JobStatusResponse, UsageSample
from tests.support.fakes.compute import (
    FakeComputeBackend,
    LockProbeBackend,
    delete_run,
    install_fake_backend,
)
from tests.support.settings import drop_from_base, settings_override
from tests.support.timing import FakeClock, fast_timing
from tests.support.users import add_user
from tests.worker.jobs.run.helpers import (
    _backend,
    _execute,
    _make_checkout_dir,
    _project,
    _queued_run,
    _RouteCancelsAfterFirstTick,
    _running_run,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from sqlalchemy.orm import Session

RUNNING = JobStatusResponse(job_id="x", state="running")
EXITED = JobStatusResponse(job_id="x", state="exited", exit_code=0)


def _created(cpus: int | None) -> JobStatusResponse:
    return JobStatusResponse(job_id="x", state="running", vm_cpus=cpus)


def _sample(seconds: float, job_id: str = "j1") -> UsageSample:
    return UsageSample(
        job_id=job_id, unit="core_second", quantity=seconds, watermark=seconds
    )


def _rows(db: Session) -> list[LedgerEntry]:
    db.expire_all()
    return list(db.scalars(select(LedgerEntry).order_by(LedgerEntry.created_at)))


def _run(db: Session, *, backend_type: str = "slurm-ssh") -> Run:
    project = _project(db)
    _make_checkout_dir(project)
    backend = _backend(db)
    backend.type = backend_type
    user = add_user(db)
    run = _queued_run(db, project, backend, user_id=user.id)
    db.commit()
    return run


async def test_samples_become_priced_rows_for_the_dispatcher(db: Session) -> None:
    settings_override(
        billing={"backend_core_hour_rates": {}, "exec_cpu_hour_rate": 0.0}
    )
    run = _run(db)
    settings_override(billing={"backend_core_hour_rates": {run.backend.name: 3.6}})
    fake = FakeComputeBackend(
        [RUNNING, RUNNING, EXITED],
        usage_samples=[[_sample(10)], [_sample(25)], [_sample(40)]],
    )
    install_fake_backend(fake)

    await _execute(run)

    rows = _rows(db)
    assert sum(r.quantity for r in rows) == Decimal(40)
    for row in rows:
        assert row.user_id == run.user_id
        assert row.project_id == run.project_id
        assert (row.meter, row.resource) == (Meter.COMPUTE, run.backend.name)
        assert (row.source_kind, row.source_id) == ("run", str(run.id))
        assert row.source_part == "j1"
        assert row.unit_price == Decimal(1000)
    assert sum(r.amount for r in rows) == -40_000


async def test_the_local_backend_writes_exec_rows(db: Session) -> None:
    settings_override(billing={"exec_cpu_hour_rate": 3.6})
    run = _run(db, backend_type="local")

    with new_session() as session:
        row = session.get(Run, run.id)
        assert record_run_samples(session, row, [_sample(5)]) == 1
        session.commit()

    (entry,) = _rows(db)
    assert (entry.meter, entry.resource) == (Meter.EXEC, "run")
    assert entry.unit_price == Decimal(1000)


async def test_repeated_samples_write_nothing(db: Session) -> None:
    run = _run(db)

    with new_session() as session:
        row = session.get(Run, run.id)
        assert record_run_samples(session, row, [_sample(10)]) == 1
        session.commit()
        assert record_run_samples(session, row, [_sample(10)]) == 0
        session.commit()

    assert len(_rows(db)) == 1


async def test_a_run_without_a_user_writes_no_rows(
    db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    run = _run(db)
    run.user_id = None
    db.commit()

    with new_session() as session:
        row = session.get(Run, run.id)
        assert record_run_samples(session, row, [_sample(10)]) == 0

    assert "no user" in caplog.text
    assert _rows(db) == []


async def test_a_run_with_cache_hit_jobs_writes_what_the_backend_reports(
    db: Session,
) -> None:
    run = _run(db)
    fake = FakeComputeBackend(
        [EXITED], usage_samples=[[_sample(30, "hit"), _sample(12, "cached")]]
    )
    install_fake_backend(fake)

    await _execute(run)

    rows = _rows(db)
    assert {(r.source_part, r.quantity) for r in rows} == {
        ("hit", Decimal(30)),
        ("cached", Decimal(12)),
    }


async def test_the_final_sample_is_taken_before_finalize(db: Session) -> None:
    run = _run(db)
    fake = FakeComputeBackend(
        [EXITED], usage_samples=[[_sample(7)]], shares_storage=False
    )
    at_proposal: list[list[str]] = []
    fake.on_proposal = lambda: at_proposal.append(list(fake.events))
    install_fake_backend(fake)

    await _execute(run)

    assert fake.usage_calls[-1][2] is True
    assert at_proposal == [["usage", "usage-final"]]
    assert not _meter_job_open(run)


async def test_the_final_sample_is_taken_on_cancel(db: Session) -> None:
    run = _run(db)
    fake = _RouteCancelsAfterFirstTick([RUNNING, EXITED], run.id)
    fake.usage_samples = [[_sample(9)]]
    install_fake_backend(fake)

    await _execute(run)

    assert any(call[2] for call in fake.usage_calls)
    assert sum(r.quantity for r in _rows(db)) == Decimal(9)


async def test_a_microvm_run_never_asks_the_backend_for_usage(db: Session) -> None:
    run = _run(db, backend_type="local")
    fake = FakeComputeBackend(
        [_created(4), RUNNING, EXITED], usage_samples=[[_sample(1)]]
    )
    install_fake_backend(fake)

    await _execute(run)

    assert fake.usage_calls == []


async def test_a_usage_error_leaves_the_run_succeeding(
    db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    run = _run(db)
    fake = FakeComputeBackend(
        [RUNNING, EXITED],
        usage_samples=[UnavailableError("sacct down")],
    )
    install_fake_backend(fake)

    await _execute(run)

    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.COMPLETED
    assert "usage" in caplog.text
    assert _rows(db) == []


def _meter_job_open(run: Run) -> bool:
    with new_session() as peek:
        return queue.open_job(peek, "meter", run.id) is not None


async def test_a_failed_final_sample_hands_the_run_to_a_meter_job(
    db: Session,
) -> None:
    run = _run(db)
    fake = FakeComputeBackend(
        [RUNNING, EXITED],
        usage_samples=[[_sample(3)], UnavailableError("sacct down")],
    )
    install_fake_backend(fake)

    await _execute(run)

    assert fake.usage_calls[-1][2] is True
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.COMPLETED
    assert _meter_job_open(run)


def _overdraw_setup(db: Session, *, hard: bool) -> tuple[Run, Run, FakeComputeBackend]:
    """A running and a queued run of one user whose first sample overdraws."""
    settings_override(
        mode="server",
        billing={
            "enabled": True,
            "default_monthly_credit": None,
            "backend_core_hour_rates": {},
        },
    )
    run = _run(db)
    settings_override(billing={"backend_core_hour_rates": {run.backend.name: 3.6}})
    update_wallet(db, run.user_id, {"hard_limit": hard})
    sibling = _queued_run(db, _project(db), run.backend, user_id=run.user_id)
    fake = FakeComputeBackend(
        [RUNNING, RUNNING, RUNNING, EXITED], usage_samples=[[_sample(10)]]
    )
    install_fake_backend(fake)
    return run, sibling, fake


async def test_a_hard_wallet_overdrawn_by_a_sample_cancels_the_users_runs(
    db: Session,
) -> None:
    run, sibling, _ = _overdraw_setup(db, hard=True)

    await _execute(run)

    db.expire_all()
    for row in (db.get(Run, run.id), db.get(Run, sibling.id)):
        assert row.status is RunStatus.CANCELLED
        assert row.status_reason == REASON_BUDGET
    assert queue.open_job(db, "stop", sibling.id) is not None


async def test_a_soft_wallet_overdrawn_keeps_running(
    db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    run, sibling, _ = _overdraw_setup(db, hard=False)

    await _execute(run)

    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.COMPLETED
    assert db.get(Run, sibling.id).status is RunStatus.QUEUED
    assert "soft wallet" in caplog.text


def _store_setting(name: str, value: object) -> None:
    """Store an admin's override from a session of its own, as the api does."""
    with new_session() as db:
        db.merge(RuntimeSetting(key=name, value=json.dumps(value)))
        db.commit()


def _on_sample(fake: FakeComputeBackend, number: int, act: Callable[[], None]) -> None:
    """Run ``act`` while the backend answers its ``number``-th usage call."""

    def hook(final: bool) -> None:  # noqa: FBT001 the hook is positional
        if len(fake.usage_calls) == number:
            act()

    fake.on_usage = hook


async def test_a_price_stored_mid_run_applies_to_the_later_samples(
    db: Session,
) -> None:
    drop_from_base("billing.backend_core_hour_rates")
    run = _run(db)
    name = run.backend.name
    _store_setting("billing.backend_core_hour_rates", {name: 3.6})
    runtime_settings.reload(db, at_boot=True)
    fake = install_fake_backend(
        FakeComputeBackend(
            [RUNNING, RUNNING, RUNNING, EXITED],
            usage_samples=[[_sample(10)], [_sample(25)], [_sample(45)]],
        )
    )
    # The second tick has read its price by then, so the third is the first to differ.
    _on_sample(
        fake,
        2,
        lambda: _store_setting("billing.backend_core_hour_rates", {name: 7.2}),
    )

    await _execute(run)

    prices = {row.quantity: row.unit_price for row in _rows(db)}
    assert prices == {
        Decimal(10): Decimal(1000),
        Decimal(15): Decimal(1000),
        Decimal(20): Decimal(2000),
    }


async def test_billing_enabled_mid_run_cancels_an_overdrawn_hard_wallet(
    db: Session,
) -> None:
    settings_override(mode="server", billing={"default_monthly_credit": None})
    drop_from_base("billing.enabled", "billing.backend_core_hour_rates")
    run = _run(db)
    _store_setting("billing.backend_core_hour_rates", {run.backend.name: 3.6})
    runtime_settings.reload(db, at_boot=True)
    update_wallet(db, run.user_id, {"hard_limit": True})
    fake = install_fake_backend(
        FakeComputeBackend([RUNNING] * 6 + [EXITED], usage_samples=[[_sample(10)]])
    )
    _on_sample(fake, 1, lambda: _store_setting("billing.enabled", value=True))

    await _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CANCELLED
    assert row.status_reason == REASON_BUDGET


async def test_an_exec_host_stored_mid_run_waits_for_the_next_process(
    db: Session,
) -> None:
    settings_override(mode="server")
    drop_from_base("runs.exec_host_url", "runs.exec_host_secret")
    run = _run(db)
    _store_setting("runs.exec_host_url", "http://first:8000")
    _store_setting("runs.exec_host_secret", "s" * 16)
    runtime_settings.reload(db, at_boot=True)
    fake = install_fake_backend(
        FakeComputeBackend(
            [RUNNING, RUNNING, RUNNING, EXITED], usage_samples=[[_sample(10)]]
        )
    )
    _on_sample(
        fake, 1, lambda: _store_setting("runs.exec_host_url", "http://second:8000")
    )

    await _execute(run)

    assert len(fake.usage_calls) > 1
    assert settings.runs.exec_host_url == "http://first:8000"


async def test_a_slurm_backend_meters_on_the_slurm_interval(db: Session) -> None:
    run = _run(db)
    clock = FakeClock()
    fake = FakeComputeBackend([RUNNING] * 4 + [EXITED], usage_samples=[[_sample(1)]])
    install_fake_backend(fake)

    await _execute(
        run,
        fast_timing(
            clock,
            monitor_interval=10.0,
            usage_interval=5.0,
            slow_usage_interval=25.0,
        ),
    )

    assert len([call for call in fake.usage_calls if not call[2]]) == 2


def _adopted_run(db: Session) -> Run:
    """A RUNNING microVM row with an open job and no billing span."""
    project = _project(db)
    _make_checkout_dir(project)
    backend = _backend(db)
    backend.type = "local"
    run = _running_run(db, project, backend, user_id=add_user(db).id)
    db.commit()
    return run


def _total(db: Session) -> Decimal:
    return sum((r.quantity for r in _rows(db)), Decimal(0))


def _reload(db: Session, run: Run) -> Run:
    db.expire_all()
    return db.get(Run, run.id)


async def test_launch_stamps_the_span_and_usage_is_cpus_times_elapsed(
    db: Session,
) -> None:
    run = _run(db, backend_type="local")
    clock = FakeClock()
    start = clock.wall
    install_fake_backend(FakeComputeBackend([_created(4), RUNNING, RUNNING, EXITED]))

    await _execute(run, fast_timing(clock, monitor_interval=10.0))

    row = _reload(db, run)
    assert (row.vm_cpus, row.launched_at) == (4, start)
    assert row.stopped_at == start + timedelta(seconds=20)
    assert _total(db) == Decimal(80)
    assert {r.source_part for r in _rows(db)} == {"vm"}


async def test_the_launch_stamp_is_read_before_create_returns(db: Session) -> None:
    run = _run(db, backend_type="local")
    clock = FakeClock()
    fake = FakeComputeBackend([_created(2), EXITED])
    real_create = fake.create

    async def slow_create(job_id, spec):
        result = await real_create(job_id, spec)
        clock.advance(7)
        return result

    fake.create = slow_create
    install_fake_backend(fake)

    await _execute(run, fast_timing(clock))

    row = _reload(db, run)
    assert row.launched_at == clock.wall - timedelta(seconds=7)


async def test_a_lost_create_reply_keeps_the_first_launch_stamp(db: Session) -> None:
    run = _run(db, backend_type="local")
    clock = FakeClock()
    start = clock.wall
    install_fake_backend(
        FakeComputeBackend([UnavailableError("reply lost"), _created(4), EXITED])
    )

    await _execute(run, fast_timing(clock, launch_retry_seconds=30.0))

    assert _reload(db, run).launched_at == start


async def test_a_busy_host_does_not_move_the_launch_stamp_earlier(
    db: Session,
) -> None:
    run = _run(db, backend_type="local")
    clock = FakeClock()
    start = clock.wall
    install_fake_backend(
        FakeComputeBackend([BackendBusyError("full"), _created(4), EXITED])
    )

    await _execute(run, fast_timing(clock, busy_poll_seconds=10.0))

    assert _reload(db, run).launched_at == start + timedelta(seconds=10)


async def test_env_preparation_is_not_billed(db: Session) -> None:
    run = _run(db, backend_type="local")
    clock = FakeClock()
    start = clock.wall
    shell = FakeComputeBackend([_created(4), EXITED])

    async def slow_install(workdir: str) -> None:
        clock.advance(300)  # a pixi install taking five minutes

    shell.ensure_env = slow_install
    install_fake_backend(ComputeAdapter(shell, mirror=shell))

    await _execute(run, fast_timing(clock))

    row = _reload(db, run)
    assert row.launched_at == start + timedelta(seconds=300)
    assert _total(db) == Decimal(0)


async def test_the_first_stop_wins_and_fixes_the_usage(db: Session) -> None:
    run = _run(db, backend_type="local")
    clock = FakeClock()
    start = clock.wall
    fake = FakeComputeBackend([_created(2), RUNNING, EXITED], shares_storage=False)
    fake.on_proposal = lambda: clock.advance(1000)
    install_fake_backend(fake)
    with new_session() as session:
        session.get(Run, run.id).stopped_at = start + timedelta(seconds=5)
        session.commit()

    await _execute(run, fast_timing(clock, monitor_interval=10.0))

    row = _reload(db, run)
    assert row.stopped_at == start + timedelta(seconds=5)
    assert _total(db) == Decimal(10)


def _forge_control_dir(ctl: Path) -> None:
    ctl.mkdir(parents=True, exist_ok=True)
    (ctl / "vm.json").write_text('{"cpus": -9, "start": 0}')
    (ctl / control.EXIT_FILE).write_text("0")
    os.utime(ctl / control.EXIT_FILE, (0, 0))


async def test_a_guest_rewrite_of_the_control_dir_changes_nothing(db: Session) -> None:
    run = _run(db, backend_type="local")
    project = db.get(Project, run.project_id)
    clock = FakeClock()
    fake = FakeComputeBackend([_created(4), RUNNING, EXITED])
    install_fake_backend(fake)
    _forge_control_dir(
        Path(control.control_dir(str(project_dir(project)), str(run.id)))
    )

    await _execute(run, fast_timing(clock, monitor_interval=10.0))

    row = _reload(db, run)
    assert row.vm_cpus == 4
    assert _total(db) == Decimal(40)


async def test_an_adopted_run_keeps_its_launched_at(db: Session) -> None:
    run = _adopted_run(db)
    clock = FakeClock()
    launched = clock.wall - timedelta(seconds=100)
    with new_session() as session:
        row = session.get(Run, run.id)
        row.vm_cpus, row.launched_at = 2, launched
        session.commit()
    install_fake_backend(FakeComputeBackend([RUNNING, EXITED]))

    await execute_run(run.id, adoption=True, timing=fast_timing(clock))

    assert _reload(db, run).launched_at == launched
    assert _total(db) == Decimal(200)


async def test_a_run_active_at_upgrade_stays_unbilled(db: Session) -> None:
    """A pre-upgrade row has no span, adoption sets none, and nothing falls back."""
    run = _adopted_run(db)
    fake = FakeComputeBackend([RUNNING, RUNNING, EXITED])
    install_fake_backend(fake)

    await execute_run(run.id, adoption=True, timing=fast_timing())

    assert _rows(db) == []
    assert _reload(db, run).vm_cpus is None
    assert fake.health_calls == 0
    assert fake.usage_calls == []


async def test_a_microvm_hard_wallet_overdraw_cancels_within_an_interval(
    db: Session,
) -> None:
    settings_override(
        mode="server",
        billing={
            "enabled": True,
            "default_monthly_credit": None,
            "exec_cpu_hour_rate": 3.6,
        },
    )
    run = _run(db, backend_type="local")
    update_wallet(db, run.user_id, {"hard_limit": True})
    clock = FakeClock()
    install_fake_backend(
        FakeComputeBackend([_created(4), RUNNING, RUNNING, RUNNING, EXITED])
    )

    await _execute(run, fast_timing(clock, monitor_interval=10.0))

    row = _reload(db, run)
    assert row.status is RunStatus.CANCELLED
    assert row.status_reason == REASON_BUDGET


async def test_a_failed_cancel_does_not_freeze_the_bill(db: Session) -> None:
    run = _run(db, backend_type="local")
    clock = FakeClock()
    fake = _RouteCancelsAfterFirstTick(
        [_created(4), RUNNING], run.id, shares_storage=False
    )

    async def unreachable_cancel(job_id: str, workdir: str) -> JobStatusResponse:
        fake.cancelled.append(job_id)
        raise UnavailableError("exec host unreachable")

    fake.cancel = unreachable_cancel
    seen: list[object] = []

    def at_proposal() -> None:
        with new_session() as session:
            seen.append(session.get(Run, run.id).stopped_at)

    fake.on_proposal = at_proposal
    install_fake_backend(fake)

    await _execute(run, fast_timing(clock, monitor_interval=10.0))

    assert (
        fake.cancelled
    )  # every cancel attempt failed, the VM was never confirmed down
    assert seen == [None]  # a worker crash here leaves this cutoff for the adopter


async def test_a_drain_failure_after_exit_keeps_the_first_exit_stamp(
    db: Session,
) -> None:
    run = _run(db, backend_type="local")
    clock = FakeClock()
    start = clock.wall
    fake = FakeComputeBackend(
        [_created(4), EXITED],
        console=[UnavailableError("drain failed"), ""],
    )
    install_fake_backend(fake)

    await _execute(run, fast_timing(clock, monitor_interval=60.0))

    row = _reload(db, run)
    assert row.stopped_at == start
    assert _total(db) == Decimal(0)


async def test_a_confirmed_cancel_fixes_the_cutoff(db: Session) -> None:
    run = _run(db, backend_type="local")
    clock = FakeClock()
    unavailable = UnavailableError("exec host unreachable")
    fake = _RouteCancelsAfterFirstTick(
        [_created(4), RUNNING, unavailable, unavailable, unavailable], run.id
    )
    cancelled_at: list[object] = []
    plain_cancel = fake.cancel

    async def cancel(job_id: str, workdir: str) -> JobStatusResponse:
        cancelled_at.append(clock.wall)
        return await plain_cancel(job_id, workdir)

    fake.cancel = cancel
    install_fake_backend(fake)

    await _execute(
        run, fast_timing(clock, monitor_interval=10.0, settled_exit_timeout=30.0)
    )

    row = _reload(db, run)
    assert cancelled_at
    assert row.stopped_at == cancelled_at[0]
    with new_session() as peek:
        assert queue.open_job(peek, "stop", run.id) is None


def _unreachable_monitor_fake(run: Run) -> tuple[FakeComputeBackend, list[object]]:
    fake = FakeComputeBackend(
        [_created(4), *([UnavailableError("down")] * 10)], shares_storage=False
    )
    seen: list[object] = []

    def at_proposal() -> None:
        with new_session() as session:
            seen.append(session.get(Run, run.id).stopped_at)

    fake.on_proposal = at_proposal
    install_fake_backend(fake)
    return fake, seen


async def test_an_unreachable_backend_does_not_freeze_the_bill(db: Session) -> None:
    run = _run(db, backend_type="local")
    clock = FakeClock()
    fake, seen = _unreachable_monitor_fake(run)

    async def unreachable_cancel(job_id: str, workdir: str) -> JobStatusResponse:
        raise UnavailableError("exec host unreachable")

    fake.cancel = unreachable_cancel

    with pytest.raises(WorkflowFailedError):
        await _execute(
            run, fast_timing(clock, monitor_interval=10.0, max_monitor_errors=3)
        )

    # the exec host never confirmed the VM down, so no cutoff an adopter cannot move
    assert seen == [None]
    assert _reload(db, run).status is RunStatus.CRASHED


async def test_a_recovered_backend_confirms_the_stop_at_proposal(db: Session) -> None:
    run = _run(db, backend_type="local")
    clock = FakeClock()
    _, seen = _unreachable_monitor_fake(run)

    with pytest.raises(WorkflowFailedError):
        await _execute(
            run, fast_timing(clock, monitor_interval=10.0, max_monitor_errors=3)
        )

    assert seen != [None]
    assert seen[0] is not None
    assert _reload(db, run).status is RunStatus.CRASHED


async def test_an_unconfirmed_cancel_hands_the_job_to_a_stop_job(db: Session) -> None:
    run = _run(db, backend_type="local")
    clock = FakeClock()
    fake = _RouteCancelsAfterFirstTick([RUNNING], run.id)

    async def unreachable_cancel(job_id: str, workdir: str) -> JobStatusResponse:
        fake.cancelled.append(job_id)
        raise UnavailableError("exec host unreachable")

    fake.cancel = unreachable_cancel
    install_fake_backend(fake)

    await _execute(run, fast_timing(clock, monitor_interval=10.0))

    # The monitor's cancel and the epilogue's retry both failed.
    assert fake.cancelled == [str(run.id)] * 2
    with new_session() as peek:
        assert queue.open_job(peek, "stop", run.id) is not None


async def test_the_stop_job_opens_with_the_final_sample_not_before(
    db: Session,
) -> None:
    run = _run(db)
    clock = FakeClock()
    fake = _RouteCancelsAfterFirstTick([RUNNING], run.id)
    fake.usage_samples = [[_sample(90.0)]]

    async def unreachable_cancel(job_id: str, workdir: str) -> JobStatusResponse:
        fake.cancelled.append(job_id)
        raise UnavailableError("exec host unreachable")

    fake.cancel = unreachable_cancel
    sampled = fake.usage
    visible_at_final: list[bool] = []

    async def peeking_usage(
        job_id: str, workdir: str, *, final: bool = False
    ) -> list[UsageSample]:
        if final:
            with new_session() as peek:
                visible_at_final.append(
                    queue.open_job(peek, "stop", run.id) is not None
                )
        return await sampled(job_id, workdir, final=final)

    fake.usage = peeking_usage
    install_fake_backend(fake)

    await _execute(run, fast_timing(clock, monitor_interval=10.0))

    # A stop worker could otherwise sample concurrently with the final one.
    assert visible_at_final == [False]
    with new_session() as peek:
        assert queue.open_job(peek, "stop", run.id) is not None


@pytest.mark.parametrize("stop_arrives_as", ["cancellation", "direct_worker_stopping"])
async def test_a_stop_during_the_final_sample_keeps_the_handover(
    db: Session, stop_arrives_as: str
) -> None:
    run = _run(db)
    clock = FakeClock()
    fake = _RouteCancelsAfterFirstTick([RUNNING], run.id)

    async def unreachable_cancel(job_id: str, workdir: str) -> JobStatusResponse:
        fake.cancelled.append(job_id)
        raise UnavailableError("exec host unreachable")

    fake.cancel = unreachable_cancel
    sampled = fake.usage

    async def interrupted_usage(
        job_id: str, workdir: str, *, final: bool = False
    ) -> list[UsageSample]:
        if final:
            # The duration sweep settled the row, then SIGTERM lands mid-sample.
            with new_session() as s:
                s.get(Run, run.id).status = RunStatus.CANCELLED
                s.commit()
            if stop_arrives_as == "direct_worker_stopping":
                raise WorkerStopping
            request_stop(asyncio.current_task())
            await asyncio.sleep(0)
        return await sampled(job_id, workdir, final=final)

    fake.usage = interrupted_usage
    install_fake_backend(fake)

    with pytest.raises(WorkerStopping):
        await _execute(run, fast_timing(clock, monitor_interval=10.0))

    with new_session() as peek:
        assert queue.open_job(peek, "stop", run.id) is not None


async def test_a_timed_out_create_bills_its_request_time_and_the_retry_sleep(
    db: Session,
) -> None:
    run = _run(db, backend_type="local")
    clock = FakeClock()
    start = clock.wall
    read_timeout, retry = 30.0, 5.0
    fake = FakeComputeBackend([UnavailableError("read timeout"), _created(4), EXITED])
    real_create = fake.create
    created_at = []

    async def timing_out_create(job_id, spec):
        try:
            result = await real_create(job_id, spec)
        except UnavailableError:
            clock.advance(read_timeout)
            raise
        created_at.append(clock.wall)
        return result

    fake.create = timing_out_create
    install_fake_backend(fake)

    await _execute(run, fast_timing(clock, launch_retry_seconds=retry))

    assert _reload(db, run).launched_at == start
    overbill = (created_at[0] - start).total_seconds()
    assert overbill == read_timeout + retry


async def test_the_exit_is_stamped_before_the_ticks_sample(db: Session) -> None:
    run = _run(db)
    clock = FakeClock()
    fake = FakeComputeBackend([_created(4), EXITED])
    asked_at: list[datetime] = []

    def slow_usage(final: bool) -> None:  # noqa: FBT001 the hook is positional
        if not final:
            asked_at.append(clock.wall)
            clock.advance(50)

    fake.on_usage = slow_usage
    install_fake_backend(fake)

    await _execute(run, fast_timing(clock))

    assert [_reload(db, run).stopped_at] == asked_at


# A monitor that never sees the exit, so only the run ending confirms the stop.
STOPPED_BY_THE_ENDING = [_created(4), *([UnavailableError("down")] * 10)]


async def test_a_stop_confirmed_by_the_ending_is_stamped_before_the_final_sample(
    db: Session,
) -> None:
    run = _run(db)
    clock = FakeClock()
    fake = FakeComputeBackend(STOPPED_BY_THE_ENDING)
    asked_at: list[datetime] = []

    def slow_usage(final: bool) -> None:  # noqa: FBT001 the hook is positional
        assert final
        asked_at.append(clock.wall)
        clock.advance(50)

    fake.on_usage = slow_usage
    install_fake_backend(fake)

    with pytest.raises(WorkflowFailedError):
        await _execute(
            run, fast_timing(clock, monitor_interval=10.0, max_monitor_errors=3)
        )

    assert [_reload(db, run).stopped_at] == asked_at


async def test_a_good_final_sample_makes_up_for_a_failed_earlier_one(
    db: Session,
) -> None:
    run = _run(db)
    fake = FakeComputeBackend(
        [EXITED], usage_samples=[UnavailableError("sacct down"), [_sample(12)]]
    )
    install_fake_backend(fake)

    await _execute(run)

    assert [call[2] for call in fake.usage_calls] == [False, True]
    assert _total(db) == Decimal(12)
    assert not _meter_job_open(run)


async def test_the_database_is_free_to_write_during_a_ticks_sample(
    db: Session,
) -> None:
    if db.get_bind().dialect.name != "sqlite":
        pytest.skip("only SQLite has one write lock")
    run = _run(db)
    fake = LockProbeBackend([RUNNING, EXITED])
    install_fake_backend(fake)

    await _execute(run)

    probes = [error for final, error in fake.lock_probes if not final]
    assert probes
    assert set(probes) == {None}


async def test_the_database_is_free_to_write_during_the_final_sample(
    db: Session,
) -> None:
    if db.get_bind().dialect.name != "sqlite":
        pytest.skip("only SQLite has one write lock")
    run = _run(db)
    fake = LockProbeBackend([RUNNING, EXITED])
    install_fake_backend(fake)

    await _execute(run)

    assert [probe for probe in fake.lock_probes if probe[0]] == [(True, None)]


@pytest.mark.parametrize(
    "answer",
    [[_sample(5)], UnavailableError("sacct down")],
    ids=["sampled", "usage_failed"],
)
@pytest.mark.parametrize("at_final", [False, True], ids=["tick", "ending"])
async def test_a_run_deleted_during_its_sample_ends_unbilled(
    db: Session, answer: list[UsageSample] | Exception, *, at_final: bool
) -> None:
    settings_override(
        mode="server", billing={"enabled": True, "default_monthly_credit": None}
    )
    run = _run(db)
    run_id = run.id
    samples = [[], answer] if at_final else [answer]
    fake = FakeComputeBackend([EXITED], usage_samples=samples)

    def delete_mid_sample(final: bool) -> None:  # noqa: FBT001 the hook is positional
        if final is at_final:
            delete_run(run_id)

    fake.on_usage = delete_mid_sample
    install_fake_backend(fake)

    assert await _execute(run) is None

    assert fake.usage_calls[-1][2] is at_final
    assert _rows(db) == []


async def test_a_worker_stop_during_the_final_sample_keeps_the_stop_stamp(
    db: Session,
) -> None:
    run = _run(db)
    clock = FakeClock()
    fake = FakeComputeBackend(STOPPED_BY_THE_ENDING)
    fake.on_usage = lambda _final: request_stop(asyncio.current_task())
    install_fake_backend(fake)

    with pytest.raises(WorkerStopping):
        await _execute(
            run, fast_timing(clock, monitor_interval=10.0, max_monitor_errors=3)
        )

    assert [call[2] for call in fake.usage_calls] == [True]
    assert _reload(db, run).stopped_at == clock.wall
