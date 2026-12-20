"""The `study_close` family and the close service."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend.agent import study_close_tools
from pypsa_app.backend.errors import ConflictError, ForbiddenError, UnprocessableError
from pypsa_app.backend.models import (
    AgentSession,
    Project,
    ProjectRole,
    Study,
    StudyRun,
    User,
    utcnow,
)
from pypsa_app.backend.services.study.close import close_study_for_run
from pypsa_app.backend.services.study.lifecycle import open_study_of
from tests.support.agent import run_context
from tests.support.networks import add_network
from tests.support.study import study_for, study_run
from tests.support.study_env import study_env, study_settings
from tests.support.users import add_member, add_project, add_user, editor_access

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import FastAPI
    from sqlalchemy.orm import Session

    from pypsa_app.backend.agent.deps import TurnDeps
    from pypsa_app.backend.models import Project, Study, User


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    """Applied on both database legs, so `db`-only tests run in this mode too."""
    return study_settings()


@pytest.fixture
def env(
    app: FastAPI,
    db: Session,
    tmp_path: Path,
) -> tuple[Session, User, Project, AgentSession, Study, TurnDeps]:
    return study_env(db, tmp_path)


def _solved_run(
    db: Session, project: Project, study: Study, *, verdict: str | None = "pass"
) -> tuple[Any, str]:
    network = add_network(project)
    run = study_run(db, study=study, verify=[("solved", network)])
    row = db.get(StudyRun, run.id)
    row.verdict = verdict
    db.commit()
    return run, network


async def test_close_study_closes_the_study_and_strips_the_skill(env) -> None:
    db, _user, project, session, study, deps = env
    run, _network = _solved_run(db, project, study)

    result = await study_close_tools.close_study(run_context(deps), str(run.id))

    assert result == {"closed": True, "run_id": str(run.id)}
    db.expire_all()
    assert study.closed_at is not None
    assert study.result_run_id == run.id
    assert open_study_of(db, session.id) is None


async def test_close_study_refuses_a_run_of_another_study(env) -> None:
    db, _user, project, session, study, deps = env
    other = study_for(db, session)
    study.closed_at = utcnow()
    db.commit()
    run, _ = _solved_run(db, project, study)

    result = await study_close_tools.close_study(run_context(deps), str(run.id))

    assert result == {"error": "run does not belong to this study"}
    assert open_study_of(db, session.id).id == other.id


@pytest.mark.parametrize("verdict", ["fail", "transient", "infra-error"])
async def test_close_study_refuses_a_non_pass_verdict(env, verdict: str) -> None:
    db, _user, project, _session, study, deps = env
    run, _ = _solved_run(db, project, study, verdict=verdict)

    result = await study_close_tools.close_study(run_context(deps), str(run.id))

    assert verdict in result["error"]
    db.expire_all()
    assert study.closed_at is None


async def test_close_study_refuses_an_unsettled_run(env) -> None:
    db, _user, project, _session, study, deps = env
    run, _ = _solved_run(db, project, study, verdict=None)

    result = await study_close_tools.close_study(run_context(deps), str(run.id))

    assert result == {"error": "the run is not settled"}


async def test_close_study_refuses_a_missing_solved_record(env) -> None:
    db, _user, _project, _session, study, deps = env
    run = study_run(db, study=study, verify=[("solved", "networks/missing.record")])
    db.get(StudyRun, run.id).verdict = "pass"
    db.commit()

    result = await study_close_tools.close_study(run_context(deps), str(run.id))

    assert result == {"error": "the run's solved verify network is not a ready record"}
    db.expire_all()
    assert study.closed_at is None


async def test_close_study_refuses_a_run_with_no_solved_verify_entry(env) -> None:
    db, _user, project, _session, study, deps = env
    run = study_run(db, study=study, verify=[("prepared", add_network(project))])
    db.get(StudyRun, run.id).verdict = "pass"
    db.commit()

    result = await study_close_tools.close_study(run_context(deps), str(run.id))

    assert "not a ready record" in result["error"]


async def test_close_study_with_a_bad_run_id_is_an_error_result(env) -> None:
    *_rest, deps = env

    result = await study_close_tools.close_study(run_context(deps), "not-a-uuid")

    assert "run_id" in result["error"]


# --- close_study_for_run, the service --------------------------------------------


def _service_env(env) -> tuple[Session, User, Project, AgentSession, Study]:
    db, user, project, session, study, _deps = env
    return db, user, project, session, study


def test_close_study_for_run_needs_an_editor(env) -> None:
    db, _user, project, session, study = _service_env(env)
    run, _ = _solved_run(db, project, study)
    viewer = add_user(db)
    add_member(db, project, viewer)

    with pytest.raises(ForbiddenError):
        close_study_for_run(
            db, editor_access(project, viewer, ProjectRole.VIEWER), session, run.id
        )

    assert open_study_of(db, session.id) is not None


def test_close_study_for_run_of_a_run_in_another_project_is_422(env) -> None:
    db, user, project, session, _study = _service_env(env)
    other = add_project(db, user, name="other")
    other_session = AgentSession(user_id=user.id, project_id=other.id)
    db.add(other_session)
    db.commit()
    foreign, _ = _solved_run(db, other, study_for(db, other_session))

    for run_id in (foreign.id, uuid.uuid4()):
        with pytest.raises(UnprocessableError, match="does not belong to this study"):
            close_study_for_run(db, editor_access(project, user), session, run_id)


def test_close_study_for_run_refuses_a_network_of_another_project(env) -> None:
    db, user, project, session, study = _service_env(env)
    other = add_project(db, user, name="other")
    foreign = add_network(other)
    run = study_run(db, study=study, verify=[("solved", foreign)])
    db.get(StudyRun, run.id).verdict = "pass"
    db.commit()

    with pytest.raises(ConflictError, match="not a ready record"):
        close_study_for_run(db, editor_access(project, user), session, run.id)


def test_close_study_for_run_closes_on_a_ready_solved_network(env) -> None:
    db, user, project, session, study = _service_env(env)
    run, _ = _solved_run(db, project, study)

    before = {c.name: getattr(session, c.name) for c in AgentSession.__table__.columns}

    close_study_for_run(db, editor_access(project, user), session, run.id)

    db.expire_all()
    assert study.closed_at is not None
    assert study.result_run_id == run.id
    session = db.get(AgentSession, session.id)
    assert before == {
        c.name: getattr(session, c.name) for c in AgentSession.__table__.columns
    }
