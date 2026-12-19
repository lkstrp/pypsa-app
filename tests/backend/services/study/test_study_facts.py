"""The facts the study's `Next` conditions read, answered from the study row."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
from sqlalchemy.exc import NoResultFound

from pypsa_app.backend.services.study.facts import study_facts
from tests.support.agent_monitors import add_session
from tests.support.study import GOOD_SPECS, settle_all, study_for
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
