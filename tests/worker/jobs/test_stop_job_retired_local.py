"""A stop job open when the local backend retires keeps reaching the exec host."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend import jobs
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.jobs import Outcome
from pypsa_app.backend.models import BackendType, ComputeBackendRow, RunStatus
from pypsa_app.backend.services.runs import compute
from pypsa_app.worker.jobs import stop as job
from tests.support.fakes.compute import FakeComputeBackend
from tests.support.users import add_user
from tests.worker.jobs.run.helpers import _make_clone_dir, _project, _queued_run

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def test_stop_job_on_retired_local_row_reaches_the_host(db: Session) -> None:
    project = _project(db)
    _make_clone_dir(project)
    user = add_user(db)
    local = ComputeBackendRow(name="local", type=BackendType.LOCAL, is_active=True)
    db.add(local)
    db.commit()
    run = _queued_run(db, project, local, user_id=user.id)
    run.status = RunStatus.CANCELLED
    jobs.mark_done(db, "run", run.id)
    jobs.enqueue(db, "stop", run.id, group_key=f"run:{run.id}")
    # RUNS_LOCAL_ENABLED=false at the next boot retires the row.
    local.is_active = False
    db.commit()

    fake = FakeComputeBackend()

    def resolve(row: ComputeBackendRow) -> FakeComputeBackend:
        if not row.is_active:
            raise UnavailableError(f"backend {row.name} is inactive")
        return fake

    compute.resolver.install(resolve)

    outcome = job.entry(run.id)
    assert fake.cancelled == [str(run.id)], f"outcome {outcome}, no cancel sent"
    assert outcome == Outcome.SETTLED
