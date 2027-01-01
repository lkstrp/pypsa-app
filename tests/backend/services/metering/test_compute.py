"""Run samples become ledger rows under the meter their backend kind declares."""

import contextlib
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import delete, event, select
from sqlalchemy.orm import Session

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    ComputeBackendRow,
    LedgerEntry,
    Meter,
    Project,
    Run,
    RunStatus,
)
from pypsa_app.backend.services.metering.compute import meter_spec, record_run_samples
from pypsa_app.backend.services.runs.compute.kinds.base import MeterSpec, UsageSource
from pypsa_app.backend.services.runs.compute.kinds.local import LocalKind
from pypsa_app.backend.services.runs.compute.kinds.registry import KINDS, kinds
from runner import UsageSample
from tests.support.settings import settings_override
from tests.support.study import add_backend
from tests.support.users import add_user
from tests.support.worlds import *  # noqa: F403

EXEC = MeterSpec(Meter.EXEC, "run", UsageSource.VM, slow_usage=False)


class _FakeKind(LocalKind):
    name = "fake"

    def meter(self, row: ComputeBackendRow) -> MeterSpec:
        return MeterSpec(Meter.COMPUTE, "fake-resource", UsageSource.BACKEND)


def _run(db: Session, kind: str) -> Run:
    user = add_user(db)
    project = Project(name=f"p-{uuid.uuid4().hex[:6]}")
    db.add(project)
    backend = add_backend(db, "hpc", kind=kind)
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        backend_id=backend.id,
        workflow="wf",
        status=RunStatus.QUEUED,
        user_id=user.id,
    )
    db.add(run)
    db.commit()
    return run


def _sample() -> UsageSample:
    return UsageSample(job_id="j1", unit="core_second", quantity=5)


def _entry(db: Session) -> LedgerEntry:
    return db.scalars(select(LedgerEntry)).one()


def test_no_backend_and_unknown_kind_meter_as_exec() -> None:
    assert meter_spec(None) == EXEC
    row = ComputeBackendRow(name="old", type="gone", is_active=True)
    assert meter_spec(row) == EXEC


def test_slurm_samples_are_compute_rows_priced_by_backend(db: Session) -> None:
    settings_override(
        billing={"exec_cpu_hour_rate": 0.0, "backend_core_hour_rates": {"hpc": 36}}
    )
    run = _run(db, "slurm-ssh")
    assert meter_spec(run.backend).slow_usage is True
    assert record_run_samples(db, run, [_sample()]) == 1
    entry = _entry(db)
    assert (entry.meter, entry.resource) == (Meter.COMPUTE, "hpc")
    assert entry.unit_price == Decimal(10_000)


def test_local_samples_are_exec_rows_priced_by_exec_rate(db: Session) -> None:
    settings_override(billing={"exec_cpu_hour_rate": 3600})
    run = _run(db, "local")
    assert meter_spec(run.backend) == EXEC
    assert record_run_samples(db, run, [_sample()]) == 1
    entry = _entry(db)
    assert (entry.meter, entry.resource) == (Meter.EXEC, "run")
    assert entry.unit_price == Decimal(1_000_000)


def test_a_fake_kind_writes_rows_under_its_resource(db: Session) -> None:
    kinds.install({kind.name: kind for kind in (*KINDS, _FakeKind())})
    run = _run(db, "fake")
    assert record_run_samples(db, run, [_sample()]) == 1
    entry = _entry(db)
    assert (entry.meter, entry.resource) == (Meter.COMPUTE, "fake-resource")


def test_samples_of_a_deleted_project_still_charge_the_user(db: Session) -> None:
    run = _run(db, "slurm-ssh")
    db.refresh(run)
    user_id, _ = run.user_id, run.backend
    # Detached, `run` still names the project its row cascades away with.
    db.expunge(run)
    with new_session() as other:
        other.delete(other.get(Project, run.project_id))
        other.commit()
    first = [
        UsageSample(job_id=job, unit="core_second", quantity=5) for job in ("j1", "j2")
    ]
    assert record_run_samples(db, run, first) == 2
    db.commit()
    later = UsageSample(job_id="j1", unit="core_second", quantity=8)
    assert record_run_samples(db, run, [later]) == 1
    db.commit()
    rows = db.scalars(select(LedgerEntry)).all()
    assert sorted((r.source_part, r.quantity) for r in rows) == [("j1", 8), ("j2", 5)]
    assert {(r.user_id, r.project_id) for r in rows} == {(user_id, None)}


def _job(job_id: str, quantity: float) -> UsageSample:
    return UsageSample(job_id=job_id, unit="core_second", quantity=quantity)


def _postgres_only(db: Session) -> None:
    if db.get_bind().dialect.name != "postgresql":
        pytest.skip("SQLite has a single writer")


def test_writers_with_the_jobs_in_opposite_order_both_finish(db: Session) -> None:
    _postgres_only(db)
    run_id = _run(db, "slurm-ssh").id
    both_wrote = threading.Barrier(2)

    def pause_after_entry(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        if not statement.startswith("INSERT INTO ledger"):
            return
        # Both reach this only when they start on different jobs, the deadlock case.
        with contextlib.suppress(threading.BrokenBarrierError):
            both_wrote.wait(0.5)

    def write(samples: list[UsageSample]) -> None:
        with new_session() as session:
            event.listen(
                session.connection(), "after_cursor_execute", pause_after_entry
            )
            record_run_samples(session, session.get(Run, run_id), samples)
            session.commit()

    with ThreadPoolExecutor(2) as pool:
        writers = [
            pool.submit(write, [_job("j1", 5), _job("j2", 5)]),
            pool.submit(write, [_job("j2", 8), _job("j1", 8)]),
        ]
        for writer in writers:
            writer.result(timeout=20)

    rows = db.scalars(select(LedgerEntry)).all()
    assert sorted((r.source_part, r.quantity) for r in rows) == [("j1", 8), ("j2", 8)]


def test_a_project_delete_waits_for_open_samples(db: Session) -> None:
    _postgres_only(db)
    run = _run(db, "slurm-ssh")
    run_id, user_id, project_id = run.id, run.user_id, run.project_id
    record_run_samples(db, run, [_job("j1", 5)])
    db.commit()
    deleted = threading.Event()

    def delete_project() -> None:
        with new_session() as other:
            other.execute(delete(Project).where(Project.id == project_id))
            other.commit()
        deleted.set()

    with new_session() as session, ThreadPoolExecutor(1) as pool:
        row = session.get(Run, run_id)
        # A raise takes no lock on the project by itself, the next insert does.
        record_run_samples(session, row, [_job("j1", 8)])
        deletion = pool.submit(delete_project)
        assert not deleted.wait(0.5)
        record_run_samples(session, row, [_job("j2", 5)])
        session.commit()
        deletion.result(timeout=20)

    db.expire_all()
    rows = db.scalars(select(LedgerEntry)).all()
    assert sorted((r.source_part, r.quantity) for r in rows) == [("j1", 8), ("j2", 5)]
    assert {(r.user_id, r.project_id) for r in rows} == {(user_id, None)}
