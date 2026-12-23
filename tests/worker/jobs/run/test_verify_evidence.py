"""A workdir study run records its verify evidence as its run job ends."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.models import AgentSession, StudyRun, utcnow
from pypsa_app.backend.workdir.paths import project_dir
from pypsa_app.worker.jobs.run import WorkflowFailedError
from runner._models import JobStatusResponse
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend
from tests.support.study import study_for
from tests.support.users import add_user
from tests.worker.jobs.run.helpers import (
    _backend,
    _execute,
    _make_checkout_dir,
    _project,
    _queued_run,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Run

SOLVED = "results/networks/solved.nc"
COLLECTED = "results/summary.csv"


def _study_run(db: Session) -> Run:
    project = _project(db)
    _make_checkout_dir(project)
    user = add_user(db)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    study = study_for(db, session)
    run = _queued_run(db, project, _backend(db), study_id=study.id)
    db.add(
        StudyRun(
            run_id=run.id,
            study_id=study.id,
            bundle={},
            verify=[
                {"stage": "solved", "path": SOLVED},
                {"stage": "collected", "path": COLLECTED},
            ],
            submitted_at=utcnow(),
        )
    )
    db.commit()
    network = project_dir(project) / SOLVED
    network.parent.mkdir(parents=True)
    network.write_bytes(b"network")
    return run


async def test_a_completed_workdir_run_records_its_evidence(db: Session) -> None:
    run = _study_run(db)
    install_fake_backend(
        FakeComputeBackend([JobStatusResponse(job_id="x", state="exited", exit_code=0)])
    )

    await _execute(run)

    db.expire_all()
    assert db.get(StudyRun, run.id).verify_evidence == [
        {"stage": "solved", "path": SOLVED, "present": True, "hash": None},
        {"stage": "collected", "path": COLLECTED, "present": False, "hash": None},
    ]


async def test_a_failed_workdir_run_records_none(db: Session) -> None:
    run = _study_run(db)
    install_fake_backend(
        FakeComputeBackend([JobStatusResponse(job_id="x", state="exited", exit_code=1)])
    )

    with pytest.raises(WorkflowFailedError):
        await _execute(run)

    db.expire_all()
    assert db.get(StudyRun, run.id).verify_evidence is None
