"""Run samples become ledger rows under the meter their backend kind declares."""

import uuid
from decimal import Decimal

from sqlalchemy import select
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
    return UsageSample(job_id="j1", unit="core_second", quantity=5, watermark=5)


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
        UsageSample(job_id=job, unit="core_second", quantity=5, watermark=5)
        for job in ("j1", "j2")
    ]
    assert record_run_samples(db, run, first) == 2
    db.commit()
    later = UsageSample(job_id="j1", unit="core_second", quantity=8, watermark=8)
    assert record_run_samples(db, run, [later]) == 1
    db.commit()
    rows = db.scalars(select(LedgerEntry)).all()
    assert sorted((r.source_part, r.quantity) for r in rows) == [
        ("j1", 3),
        ("j1", 5),
        ("j2", 5),
    ]
    assert {(r.user_id, r.project_id) for r in rows} == {(user_id, None)}
