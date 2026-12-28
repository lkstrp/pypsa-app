"""The change path over its rows and the real chat graph, from the run to the
close and back to the stage the study came through. No run executes."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from contextgraph import Refused
from pypsa_app.backend.errors import ConflictError
from pypsa_app.backend.models import RunStatus, Study, StudyRun
from pypsa_app.backend.services.assistant.graph import (
    current_node,
    current_step,
    message_steps,
)
from pypsa_app.backend.services.runs.status import transition
from pypsa_app.backend.services.study.close import close_study_for_run
from pypsa_app.backend.services.study.lifecycle import open_study_of
from tests.support.jobs import drain_jobs
from tests.support.networks import stamp_record
from tests.support.study import (
    GOOD_SPECS,
    STUDY_SOLVED,
    ScopedStudy,
    change_settings,
    settle_all,
    study_for,
    study_run,
)

if TYPE_CHECKING:
    import uuid
    from pathlib import Path

    from sqlalchemy.orm import Session


@pytest.fixture
def settings_overrides(request: pytest.FixtureRequest) -> dict[str, object]:
    return change_settings(controls=getattr(request, "param", False))


class _Flow(ScopedStudy):
    """A scoped study whose runs settle and close without executing."""

    def node(self) -> str:
        return current_node(self.db, self.session.id)

    def settle(
        self,
        run_id: uuid.UUID,
        status: RunStatus = RunStatus.COMPLETED,
        *,
        solved: bool = True,
    ) -> str:
        """End the run with its recorded evidence and return the verdict."""
        row = self.db.get_one(StudyRun, run_id)
        row.verify_evidence = [
            {"path": n["path"], "present": solved or n["stage"] != "solved"}
            for n in row.verify
        ]
        self.db.commit()
        exit_code = 0 if status is RunStatus.COMPLETED else 1
        transition(self.db, run_id, status, exit_code=exit_code)
        self.db.commit()
        assert drain_jobs(kinds=("settle",)) == 1
        self.db.expire_all()
        return self.db.get_one(StudyRun, run_id).verdict

    def close(self, run_id: uuid.UUID) -> None:
        stamp_record(
            self.project,
            "results/mine/networks/solved_2050.record",
            name="solved_2050",
            source_path=STUDY_SOLVED,
        )
        close_study_for_run(self.db, self.access, self.session, run_id)


async def test_a_change_study_runs_reaches_results_closes_and_a_new_one_starts(
    db: Session, tmp_path: Path
) -> None:
    flow = _Flow(db, tmp_path)
    flow.take("study_change")
    run_id = await flow.start()
    with pytest.raises(Refused):
        flow.take("study_results", run_id=str(run_id))

    assert flow.settle(run_id) == "pass"
    flow.take("study_results", run_id=str(run_id))
    steps = message_steps(db, flow.session.id)
    # Results may lead back or out, so it waits for no stage.
    assert steps[current_step(db, flow.session.id)].next is None

    flow.close(run_id)
    assert db.get_one(Study, flow.study.id).result_run_id == run_id

    flow.take("chat", summary="closed")
    flow.take("study_scope")
    fresh = settle_all(db, study_for(db, flow.session), GOOD_SPECS)
    flow.take("study_change")
    assert fresh.id != flow.study.id
    with pytest.raises(Refused):
        flow.take("study_results", run_id=str(run_id))
    second = await flow.start()
    assert db.get_one(StudyRun, second).study_id == fresh.id


async def test_a_failed_run_is_followed_by_a_passing_one(
    db: Session, tmp_path: Path
) -> None:
    flow = _Flow(db, tmp_path)
    flow.take("study_change")
    failed = await flow.start()
    assert flow.settle(failed, RunStatus.FAILED) == "fail"
    with pytest.raises(ConflictError, match="settled fail"):
        close_study_for_run(db, flow.access, flow.session, failed)

    passed = await flow.start()
    assert flow.settle(passed) == "pass"
    flow.take("study_results", run_id=str(passed))
    flow.close(passed)

    assert db.get_one(Study, flow.study.id).result_run_id == passed


async def test_results_go_back_to_change_for_a_second_run(
    db: Session, tmp_path: Path
) -> None:
    flow = _Flow(db, tmp_path)
    flow.take("study_change")
    first = await flow.start()
    flow.settle(first)
    flow.take("study_results", run_id=str(first))

    with pytest.raises(Refused):
        flow.take("study_bundle")
    flow.take("study_change")
    second = await flow.start()

    assert flow.node() == "study_change"
    assert open_study_of(db, flow.session.id).id == flow.study.id
    assert db.get_one(StudyRun, second).study_id == flow.study.id


@pytest.mark.parametrize("settings_overrides", [True], indirect=True, ids=["controls"])
async def test_results_of_a_bundle_study_go_back_to_the_bundle(
    db: Session, tmp_path: Path
) -> None:
    flow = _Flow(db, tmp_path)
    flow.take("study_bundle")
    run = study_run(
        db, study=flow.study, status=RunStatus.QUEUED, verify=[("solved", STUDY_SOLVED)]
    )
    flow.settle(run.id)
    flow.take("study_results", run_id=str(run.id))

    with pytest.raises(Refused):
        flow.take("study_change")
    flow.take("study_bundle")

    assert flow.node() == "study_bundle"


async def test_a_run_without_its_solved_network_settles_as_a_failure(
    db: Session, tmp_path: Path
) -> None:
    flow = _Flow(db, tmp_path)
    flow.take("study_change")
    run_id = await flow.start()

    assert flow.settle(run_id, solved=False) == "fail"
    with pytest.raises(ConflictError, match="settled fail"):
        close_study_for_run(db, flow.access, flow.session, run_id)
