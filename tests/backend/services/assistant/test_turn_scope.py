"""`turn_scope` and `load_turn_session`: the turn's access, from its user alone."""

import uuid

import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import NotFoundError, UnauthenticatedError
from pypsa_app.backend.services.assistant.turn_scope import (
    load_turn_session,
    turn_scope,
)
from tests.support.users import add_project, add_user


def test_load_turn_session_is_a_404_for_a_deleted_session(engine_db: Session) -> None:
    with pytest.raises(NotFoundError):
        load_turn_session(engine_db, uuid.uuid4())


def test_turn_scope_refuses_a_deleted_user(engine_db: Session) -> None:
    project = add_project(engine_db, add_user(engine_db))

    with (
        pytest.raises(UnauthenticatedError),
        turn_scope(uuid.uuid4(), project.id, action="turn"),
    ):
        pass


def test_turn_scope_refuses_a_project_deleted_since(engine_db: Session) -> None:
    with (
        pytest.raises(NotFoundError, match="Project not found"),
        turn_scope(add_user(engine_db).id, uuid.uuid4(), action="turn"),
    ):
        pass
