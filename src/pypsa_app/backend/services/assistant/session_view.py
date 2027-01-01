"""Session and message responses: the ORM rows plus what only a query knows."""

from __future__ import annotations

from dataclasses import asdict
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select
from starlette.concurrency import run_in_threadpool

from pypsa_app.backend.models import AgentMessage
from pypsa_app.backend.schemas.agent import (
    AgentMessageResponse,
    AgentSessionSummary,
    AgentSessionView,
)
from pypsa_app.backend.schemas.cost import CostBlock
from pypsa_app.backend.schemas.session_events import MessageFrame, SessionFrame
from pypsa_app.backend.services.assistant.graph import message_steps
from pypsa_app.backend.services.assistant.monitors import active_monitors
from pypsa_app.backend.services.assistant.node_models import node_models, summaries
from pypsa_app.backend.services.assistant.versions import (
    active_messages,
    version_fields,
)
from pypsa_app.backend.services.metering import prices
from pypsa_app.backend.services.metering.ledger import session_cost
from pypsa_app.backend.services.metering.queries import message_costs

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession
    from pypsa_app.backend.services.assistant.session_log import SessionLog


def session_summaries(
    db: Session, sessions: Sequence[AgentSession]
) -> list[AgentSessionSummary]:
    """Return the sessions as a listing shows them."""
    return summaries(db, sessions, AgentSessionSummary)


def _total_tokens(db: Session, session_id: uuid.UUID) -> int | None:
    """Input plus output tokens over all the session's messages."""
    total = db.scalar(
        select(
            func.sum(
                func.coalesce(AgentMessage.input_tokens, 0)
                + func.coalesce(AgentMessage.output_tokens, 0)
            )
        ).where(
            AgentMessage.session_id == session_id,
            AgentMessage.input_tokens.is_not(None)
            | AgentMessage.output_tokens.is_not(None),
        )
    )
    return None if total is None else int(total)


def _view_fields(db: Session, session: AgentSession) -> dict[str, Any]:
    db.refresh(session)
    return {
        "id": session.id,
        "project_id": session.project_id,
        "parent_session_id": session.parent_session_id,
        "parent_message_id": session.parent_message_id,
        "name": session.name,
        "node_models": node_models(db, session.model_overrides),
        "created_at": session.created_at,
        "updated_at": session.updated_at,
        "monitors": active_monitors(db, [session.id]).get(session.id, []),
        "messages": message_responses(db, session),
        "total_tokens": _total_tokens(db, session.id),
        "cost": CostBlock.model_validate(asdict(session_cost(db, session.id))),
    }


async def session_view(
    log: SessionLog, db: Session, session: AgentSession
) -> AgentSessionView:
    """Return one session in full.

    The log head is read before the rows, and the session row is refreshed with them,
    so every frame at or below ``seq`` is already in the view, except the live ones
    (``text-delta``, ``part``, ``tool-result``): the turn sink publishes those before
    it saves the row, so clients gate them on the row's ``parts_seq``. Later frames
    may repeat, idempotently.
    """
    seq = await log.head(session.id)
    fields = await run_in_threadpool(_view_fields, db, session)
    return AgentSessionView(**fields, seq=seq)


def _stepless(session: AgentSession) -> set[uuid.UUID]:
    """Return the messages a fork copied without the step they were written in.

    Every copy carries the fork's first step, which only the last one, the message
    forked at, is known to belong to. A copy keeps its date, so it is older than
    its session.
    """
    copied = [m.id for m in session.messages if m.created_at < session.created_at]
    return set(copied[:-1])


def message_responses(db: Session, session: AgentSession) -> list[AgentMessageResponse]:
    """Return the session's messages, with cost, version fields and step."""
    versions = version_fields(session)
    stepless = _stepless(session)
    steps = message_steps(db, session.id)
    rows = [m for m in active_messages(session) if m.step_id in steps]
    costs = message_costs(db, [m.id for m in rows]) if prices.any_priced() else {}
    responses = []
    for message in rows:
        response = AgentMessageResponse.model_validate(message)
        response.cost = costs.get(message.id)
        if message.id not in stepless:
            response.step = steps[message.step_id]
        if message.id in versions:
            response.version_index, response.version_count = versions[message.id]
        responses.append(response)
    return responses


def message_frame(db: Session, row: AgentMessage) -> MessageFrame:
    """Return the row as a ``message`` frame.

    The frame is unrated, with its version fields, cost and step.
    """
    response = AgentMessageResponse.model_validate(row)
    if row.id not in _stepless(row.session):
        response.step = message_steps(db, row.session_id).get(row.step_id)
    if prices.any_priced():
        response.cost = message_costs(db, [row.id]).get(row.id)
    versions = version_fields(row.session)
    if row.id in versions:
        response.version_index, response.version_count = versions[row.id]
    return MessageFrame(message=response)


def session_frame(session: AgentSession) -> SessionFrame:
    """Return the session's own fields as a ``session`` frame."""
    return SessionFrame(name=session.name)
