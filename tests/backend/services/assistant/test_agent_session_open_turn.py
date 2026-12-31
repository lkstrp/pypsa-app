"""Unit tests for `open_interactive_turn`, the sync block `post_message` runs
in a threadpool."""

import contextlib
import copy
import uuid
from itertools import product

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import ConflictError
from pypsa_app.backend.models import (
    DEFAULT_SESSION_NAME,
    AgentMessage,
    AgentModel,
    AgentSession,
    Project,
    ProjectMember,
    ProjectRole,
    TitleSource,
    User,
)
from pypsa_app.backend.services.assistant import titles
from pypsa_app.backend.services.assistant.titles import apply_generated_title
from pypsa_app.backend.services.assistant.turn_open import open_interactive_turn
from pypsa_app.backend.services.assistant.turn_types import TextEntry
from tests.support.agent import (
    open_interactive,
    seed_first_exchange_session,
)
from tests.support.agent_llm import seed_agent_models


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    """Applied on both database legs, so `db`-only tests run in this mode too."""
    return {"mode": "server", "agent": {"llm_api_key": "sk-test"}}


@pytest.fixture(autouse=True)
def _default_model(db: Session) -> None:
    """One curated row keeps the assistant ready."""
    seed_agent_models(db, "stub-model")


def _user(db: Session) -> User:
    return db.scalars(select(User)).one()


def _session(db: Session, user: User, **kwargs: object) -> AgentSession:
    project = Project(name="p")
    project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.flush()
    session = AgentSession(user_id=user.id, project_id=project.id, **kwargs)
    db.add(session)
    db.commit()
    db.refresh(session)
    return session


def test_an_open_message_refuses_the_next_turn_and_adds_no_rows(db: Session) -> None:
    user = _user(db)
    for status in ("queued", "streaming"):
        session = _session(db, user)
        db.add(
            AgentMessage(
                session_id=session.id, role="assistant", parts={}, status=status
            )
        )
        db.commit()

        with contextlib.suppress(ConflictError):
            open_interactive_turn(db, session, "hello", uuid.uuid4())
            pytest.fail(f"a turn opened beside a {status} message")

        assert [m.status for m in _messages(db, session)] == [status]


# --- uq_agent_messages_streaming: the model-level index directly -----------


def _messages(db: Session, session: AgentSession) -> list[AgentMessage]:
    query = select(AgentMessage).where(AgentMessage.session_id == session.id)
    return list(db.scalars(query))


def test_the_index_holds_a_session_to_one_open_row(db: Session) -> None:
    user = _user(db)

    def add(session: AgentSession, status: str) -> None:
        db.add(
            AgentMessage(
                session_id=session.id, role="assistant", parts={}, status=status
            )
        )
        db.commit()

    for first, second in product(("streaming", "queued"), repeat=2):
        session = _session(db, user)
        add(session, first)
        # A settled row beside the open one is fine.
        add(session, "complete")
        try:
            add(session, second)
        except IntegrityError:
            db.rollback()
        assert sorted(m.status for m in _messages(db, session)) == sorted(
            ["complete", first]
        ), (first, second)


def test_a_queued_prompt_and_its_reply_carry_the_current_step(db: Session) -> None:
    session = _session(db, _user(db))
    # Off the `s1` the row's step_id defaults to, so a dropped stamp shows.
    state = copy.deepcopy(session.graph_state)
    step = state["steps"].pop("s1")
    state["steps"]["s7"] = {**step, "id": "s7"}
    state["branches"]["main"]["step_ids"] = ["s7"]
    state["step_counter"] = 7
    session.graph_state = state
    db.commit()
    message_id = uuid.uuid4()

    open_interactive_turn(db, session, "hello", message_id)

    rows = db.scalars(select(AgentMessage).where(AgentMessage.session_id == session.id))
    assert {row.role: row.step_id for row in rows} == {"user": "s7", "assistant": "s7"}


def test_open_interactive_turn_titles_session_history_ends_with_user_message(
    db: Session,
) -> None:
    user = _user(db)
    session = _session(db, user, name=DEFAULT_SESSION_NAME)

    spec = open_interactive(db, session, "  What is\n the peak   load?  ")

    assert session.name == "What is the peak load?"
    # The new pair's own user message is the prompt, not history: the very
    # first turn in a session has nothing to look back on yet.
    assert spec.history == []

    for message in db.scalars(select(AgentMessage)):
        message.status = "complete"
    db.commit()

    spec_again = open_interactive(db, session, "and now?")

    assert session.name == "What is the peak load?", "only the first message titles"
    assert spec_again.history[-1] == TextEntry(
        role="user", content="  What is\n the peak   load?  "
    )


def test_open_interactive_turn_without_a_usable_model_raises(db: Session) -> None:
    user = _user(db)
    session = _session(db, user)
    db.query(AgentModel).delete()
    db.commit()

    with pytest.raises(ConflictError):
        open_interactive_turn(db, session, "hello", uuid.uuid4())

    assert len(db.scalars(select(AgentMessage)).all()) == 0


def test_apply_generated_title_loses_to_a_rename_between_read_and_write(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = _user(db)
    session = _session(db, user, name=DEFAULT_SESSION_NAME)
    open_interactive_turn(db, session, "What is the peak load?", uuid.uuid4())
    real_derive = titles.derive_title

    def derive_then_rename(title: str) -> str:
        # Runs after the fresh read, before the UPDATE.
        with new_session() as renaming:
            row = renaming.get(AgentSession, session.id)
            row.name = "My own title"
            row.title_source = TitleSource.USER
            renaming.commit()
        return real_derive(title)

    monkeypatch.setattr(titles, "derive_title", derive_then_rename)

    result = apply_generated_title(db, session.id, "Peak load analysis")

    assert result is None
    db.expire_all()
    refreshed = db.get(AgentSession, session.id)
    assert refreshed.name == "My own title"
    assert refreshed.title_source == TitleSource.USER


def test_apply_generated_title_returns_false_on_an_empty_title(db: Session) -> None:
    user = _user(db)
    session = _session(db, user, name=DEFAULT_SESSION_NAME)
    open_interactive_turn(db, session, "What is the peak load?", uuid.uuid4())

    result = apply_generated_title(db, session.id, "   ")

    assert result is None
    db.refresh(session)
    assert session.name == "What is the peak load?"


def test_a_generated_title_stamps_its_source_and_time(db: Session) -> None:
    _, session, _ = seed_first_exchange_session(db)
    assert session.title_source == TitleSource.DERIVED
    assert session.title_set_at is None
    before = session.updated_at

    assert apply_generated_title(db, session.id, "Peak load") == "Peak load"

    db.refresh(session)
    assert session.name == "Peak load"
    assert session.title_source == TitleSource.GENERATED
    assert session.title_set_at is not None
    assert session.updated_at == before


def test_a_user_named_session_refuses_generated_titles_forever(db: Session) -> None:
    _, session, _ = seed_first_exchange_session(db)
    session.name = "My study"
    session.title_source = TitleSource.USER
    db.commit()

    assert apply_generated_title(db, session.id, "Peak load") is None
    assert apply_generated_title(db, session.id, "Another") is None
    db.refresh(session)
    assert session.name == "My study"
    assert session.title_set_at is None
