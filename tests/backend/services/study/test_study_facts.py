"""The facts the study's `Next` conditions read, answered from the study row."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy.exc import NoResultFound

from pypsa_app.backend.models import StudyRun
from pypsa_app.backend.services.study.facts import change_path, study_facts
from tests.support.agent_monitors import add_session
from tests.support.study import (
    GOOD_SPECS,
    path_settings,
    settle_all,
    study_for,
    study_run,
)
from tests.support.users import add_project, add_user

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def test_both_facts_are_false_without_an_open_study(db: Session) -> None:
    user = add_user(db)
    session = add_session(db, user, add_project(db, user))
    provide = study_facts(db)

    assert provide(str(session.id), "specs_ready") is False
    assert provide(str(session.id), "run_settled") is False


def test_specs_ready_holds_for_an_open_study_with_settled_specs(db: Session) -> None:
    user = add_user(db)
    session = add_session(db, user, add_project(db, user))
    study = study_for(db, session)
    settle_all(db, study, GOOD_SPECS)
    provide = study_facts(db)

    assert provide(str(session.id), "specs_ready") is True
    assert provide(str(session.id), "run_settled") is False


def test_a_missing_session_fails_loudly(db: Session) -> None:
    with pytest.raises(NoResultFound):
        study_facts(db)(str(uuid.uuid4()), "specs_ready")


def test_an_unknown_fact_raises_key_error(db: Session) -> None:
    user = add_user(db)
    session = add_session(db, user, add_project(db, user))
    with pytest.raises(KeyError):
        study_facts(db)(str(session.id), "nope")


@pytest.fixture
def settings_overrides(request: pytest.FixtureRequest) -> dict[str, object]:
    """The (controls, execution) pair of a parametrized test."""
    controls, execution = getattr(request, "param", (False, True))
    return path_settings(controls=controls, execution=execution)


@pytest.mark.parametrize(
    ("settings_overrides", "controls", "execution", "on_path"),
    [
        pytest.param((False, True), False, True, True, id="default"),
        pytest.param((True, True), True, True, False, id="controls"),
        pytest.param((False, False), False, False, False, id="no-execution"),
        pytest.param((True, False), True, False, False, id="controls-no-execution"),
    ],
    indirect=["settings_overrides"],
)
def test_the_change_path_needs_execution_and_no_controls(
    db: Session, *, controls: bool, execution: bool, on_path: bool
) -> None:
    user = add_user(db)
    session = add_session(db, user, add_project(db, user))
    provide = study_facts(db)

    assert provide(str(session.id), "study_controls") is controls
    assert provide(str(session.id), "exec_available") is execution
    assert change_path() is on_path


@pytest.mark.parametrize(
    ("settings_overrides", "path"),
    [
        pytest.param((False, True), "change", id="default"),
        pytest.param((True, True), "bundle", id="controls"),
    ],
    indirect=["settings_overrides"],
)
def test_a_study_without_a_run_takes_the_instances_path(db: Session, path: str) -> None:
    # As in a fork, which copies the study but not its runs.
    user = add_user(db)
    session = add_session(db, user, add_project(db, user))
    study_for(db, session)

    assert study_facts(db)(str(session.id), "study_path") == path


def test_the_study_path_is_that_of_the_latest_run(db: Session) -> None:
    user = add_user(db)
    session = add_session(db, user, add_project(db, user))
    provide = study_facts(db)
    assert provide(str(session.id), "study_path") is None
    study = study_for(db, session)

    first = study_run(db, study=study)
    assert provide(str(session.id), "study_path") == "bundle"

    second = db.get_one(StudyRun, study_run(db, study=study).id)
    second.bundle = {}
    second.submitted_at = db.get_one(StudyRun, first.id).submitted_at + timedelta(1)
    db.commit()
    assert provide(str(session.id), "study_path") == "change"
