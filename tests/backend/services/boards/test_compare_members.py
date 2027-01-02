"""A run's compare members: which records, their names and order."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import NetworkConvertingError, NotFoundError
from pypsa_app.backend.models import AgentSession, Run, Study
from pypsa_app.backend.services import boards
from pypsa_app.backend.services.boards.compare import run_members
from pypsa_app.backend.workdir.paths import project_dir
from tests.support.agent_monitors import add_run, finish_writing
from tests.support.jobs import drain_jobs
from tests.support.networks import (
    add_available_network,
    break_record,
    convert_in_place,
    listed_states,
    stamp_run_record,
    write_nc,
)
from tests.support.record_copies import solved_dispatch_network
from tests.support.users import add_project, add_user, admin_user, editor_access

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project

EUR = "https://github.com/PyPSA/pypsa-eur"


def _setup(db: Session, model_id: str | None = "pypsa-eur") -> tuple[Project, Run]:
    project = add_project(db, admin_user(db))
    project.model_id = model_id
    db.commit()
    return project, add_run(db, project=project, workflow=EUR)


def _solved_path(scenario: str, horizon: str) -> str:
    return f"results/{scenario}/networks/solved_{horizon}.nc"


def _labels(db: Session, project: Project, run: Run) -> list[str]:
    return [m.label for m in run_members(db, project, run).members]


def test_a_pathway_is_the_runs_own_results_by_horizon(db: Session) -> None:
    """An unsolved result is a member, an intermediate or another run's file is not."""
    project, run = _setup(db)
    other = add_run(db, project=project, workflow=EUR)
    stamp_run_record(project, run, _solved_path("base", "2050"), done=False)
    stamp_run_record(project, run, _solved_path("base", "2030"))
    stamp_run_record(project, run, _solved_path("base", "2040"))
    stamp_run_record(project, run, "resources/base/networks/composed_2030.nc")
    stamp_run_record(project, other, _solved_path("base", "2060"))

    members = run_members(db, project, run).members

    assert [m.label for m in members] == ["2030", "2040", "2050"]
    assert {m.scenario for m in members} == {"base"}
    assert [m.horizon for m in members] == ["2030", "2040", "2050"]
    assert [m.profile.solved for m in members] == [True, True, False]


def test_sensitivity_follows_study_order_reference_first(db: Session) -> None:
    project, run = _setup(db)
    session = AgentSession(user_id=add_user(db).id, project_id=project.id)
    db.add(session)
    db.commit()
    study = Study(
        project_id=project.id,
        session_id=session.id,
        specs={
            "scenarios": {
                "value": [
                    {"name": "reference", "varies": "-"},
                    {"name": "zeta", "varies": "x"},
                    {"name": "alpha", "varies": "y"},
                ],
                "why": "",
            }
        },
    )
    db.add(study)
    db.commit()
    run.study_id = study.id
    db.commit()
    for s in ("alpha", "zeta", "reference"):
        stamp_run_record(project, run, _solved_path(s, "2030"))
    assert _labels(db, project, run) == ["reference", "zeta", "alpha"]


def test_labels_sort_by_scenario_then_horizon(db: Session) -> None:
    project, run = _setup(db)
    for scenario, horizon in (
        ("b", "2040"),
        ("b", "2030"),
        ("a", "2040"),
        ("a", "2030"),
    ):
        stamp_run_record(project, run, _solved_path(scenario, horizon))
    assert _labels(db, project, run) == ["a 2030", "a 2040", "b 2030", "b 2040"]


def test_no_profile_falls_back_to_stems(db: Session) -> None:
    project, run = _setup(db, model_id=None)
    stamp_run_record(project, run, "out/zed.nc")
    stamp_run_record(project, run, "out/abc.nc")
    stamp_run_record(project, run, "out/unsolved.nc", done=False)
    members = run_members(db, project, run).members
    assert [m.label for m in members] == ["abc", "zed"]
    assert all(m.scenario is None and m.horizon is None for m in members)


def test_a_member_whose_source_changed_is_dropped(db: Session) -> None:
    project, run = _setup(db)
    for horizon in ("2030", "2040"):
        source = project_dir(project) / _solved_path("base", horizon)
        write_nc(source)
        convert_in_place(project, _solved_path("base", horizon), run_id=run.id)
    horizons = [m.horizon for m in run_members(db, project, run).members]
    assert horizons == ["2030", "2040"]

    write_nc(project_dir(project) / _solved_path("base", "2040"), name="rewritten")

    horizons = [m.horizon for m in run_members(db, project, run).members]
    assert horizons == ["2030"]


def test_results_beside_many_intermediates_are_the_only_records_opened(
    db: Session,
) -> None:
    project, run = _setup(db)
    for h in ("2030", "2040"):
        stamp_run_record(project, run, _solved_path("base", h), name=f"r{h}")
    for i in range(12):
        source = f"resources/base/networks/composed_{i}.nc"
        rel = stamp_run_record(project, run, source)
        break_record(project_dir(project) / rel)

    assert _labels(db, project, run) == ["2030", "2040"]


def test_unknown_run_is_404(db: Session) -> None:
    project, _ = _setup(db)
    access = editor_access(project)
    with pytest.raises(NotFoundError):
        boards.compare_view(db, access, str(uuid.uuid4()))


def _compared(db: Session, project: Project, run: Run) -> list[str]:
    boards.board(db, editor_access(project), "compare", str(run.id), convert=True)
    return _labels(db, project, run)


def test_opening_a_comparison_converts_networks_no_path_tells_solved(
    db: Session,
) -> None:
    project, run = _setup(db, model_id=None)
    finish_writing(db, run, "out/a.nc", "out/b.nc")
    for name in ("a", "b", "other"):
        add_available_network(db, project, f"out/{name}.nc", solved_dispatch_network())

    # A read in the background shows what there is.
    boards.board(db, editor_access(project), "compare", str(run.id))
    assert set(listed_states(db, project).values()) == {"available"}

    with pytest.raises(NetworkConvertingError):
        _compared(db, project, run)
    db.rollback()
    drain_jobs(kinds=("reconcile",))

    assert _compared(db, project, run) == ["a", "b"]
    assert listed_states(db, project)["out/other.record"] == "available"


def test_opening_a_comparison_of_results_leaves_the_steps(db: Session) -> None:
    project, run = _setup(db)
    result, step = _solved_path("base", "2030"), "resources/base/step.nc"
    finish_writing(db, run, result, step)
    add_available_network(db, project, step)
    add_available_network(db, project, result, solved_dispatch_network())

    assert _compared(db, project, run) == ["solved_2030"]
    assert listed_states(db, project)["resources/base/step.record"] == "available"
