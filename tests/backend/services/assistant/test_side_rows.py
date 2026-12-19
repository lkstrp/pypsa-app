"""Side-branch rows stay out of the transcript, and a new turn fails stale branches."""

import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend.models import AgentMessage, AgentSession
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.assistant import graph
from pypsa_app.backend.services.assistant.graph_store import MessageThreads
from pypsa_app.backend.services.assistant.session_view import message_responses
from pypsa_app.backend.services.assistant.turn_begin import begin_turn
from pypsa_app.backend.services.assistant.turn_input import TurnInput
from tests.support.agent import seed_turn
from tests.support.agent_llm import seed_agent_models
from tests.support.side_rows import add_side_row, spawn_open


@pytest.fixture(autouse=True)
def _models(engine_db: Session) -> None:
    runtime_settings.write(engine_db, {"agent.llm_api_key": "sk-test"}, actor="test")
    seed_agent_models(engine_db, "m1")


def _session_with_side_row(db: Session) -> tuple[AgentMessage, AgentMessage]:
    reply = seed_turn(db)
    opened = spawn_open(db, reply.session_id)
    side = add_side_row(db, reply.session_id, opened)
    db.commit()
    return reply, side


def test_the_main_steps_are_the_chat_branchs(engine_db: Session) -> None:
    reply, side = _session_with_side_row(engine_db)

    main = graph.main_step_ids(engine_db, reply.session_id)

    assert reply.step_id in main
    assert side.step_id not in main


def test_the_transcript_and_the_next_turns_history_leave_the_side_row_out(
    engine_db: Session,
) -> None:
    reply, side = _session_with_side_row(engine_db)
    session = engine_db.get(AgentSession, reply.session_id)

    shown = {m.id for m in message_responses(engine_db, session)}
    history = {
        m.id for m in MessageThreads(engine_db).rows(str(session.id), reply.step_id)
    }

    assert side.id not in shown
    assert reply.id in shown
    assert side.id not in history


def test_a_turn_start_fails_a_branch_an_earlier_turn_left_open(
    engine_db: Session,
) -> None:
    reply = seed_turn(engine_db)
    opened = spawn_open(engine_db, reply.session_id)
    engine_db.commit()

    turn = begin_turn(reply.id)

    assert isinstance(turn, TurnInput)
    engine_db.expire_all()
    branch = (
        graph.chat_engine(engine_db)
        .open(str(reply.session_id))
        .branch(opened.branch_id)
    )
    assert branch.report is not None
    assert branch.report.note == "the turn that ran it stopped"
    assert branch.report.outcome.value == "failed"
