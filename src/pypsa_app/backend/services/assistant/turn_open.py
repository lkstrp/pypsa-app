"""The shared turn-opening core, and the interactive chat opener built on it.

``open_spec`` is what the chat route and the resume path both go through. It
inserts the prompt and QUEUED assistant rows and the `turn` job the worker claims
it by, flushing only. ``open_interactive_turn`` adds the chat route's pre-checks
and titling and commits.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from contextgraph import Via
from pypsa_app.backend.errors import ConflictError, UnprocessableError
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import (
    DEFAULT_SESSION_NAME,
    OPEN_STATUSES,
    AgentMessage,
    MessageStatus,
    ProjectRole,
    utcnow,
)
from pypsa_app.backend.schemas.agent import TurnStartedResponse
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.assistant.graph import (
    MAIN,
    STUDY_ENTRY,
    chat_engine,
    current_step,
)
from pypsa_app.backend.services.assistant.titles import derive_title
from pypsa_app.backend.services.assistant.versions import last_prompt, last_reply
from pypsa_app.backend.services.llm import agent_capability
from pypsa_app.backend.services.study.asks import answer_parts, open_batch

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from contextgraph import Session as Document
    from pypsa_app.backend.models import AgentSession
    from pypsa_app.backend.schemas.agent import MessageContext
    from pypsa_app.backend.schemas.questions import QuestionAnswer
    from pypsa_app.backend.services.access.policy import Access

# Handover turns that may follow one another before the user writes again.
MAX_HANDOVER_TURNS = 2


def _require_ready(db: Session) -> None:
    if agent_capability(db).state != "ready":
        msg = (
            "The assistant is not configured. Ask an admin to enable one in "
            "Admin > Models."
        )
        raise ConflictError(msg)


def _queue_reply(
    db: Session, session: AgentSession, prompt_id: uuid.UUID, message_id: uuid.UUID
) -> AgentMessage:
    """Add a QUEUED assistant row under ``message_id`` and its `turn` job."""
    reply = AgentMessage(
        id=message_id,
        session_id=session.id,
        step_id=current_step(db, session.id),
        prompt_id=prompt_id,
        role="assistant",
        parts={},
        status=MessageStatus.QUEUED,
    )
    db.add(reply)
    queue.enqueue(db, "turn", message_id, group_key=f"session:{session.id}")
    return reply


def open_spec(
    db: Session,
    session: AgentSession,
    prompt_row: AgentMessage,
    *,
    message_id: uuid.UUID,
) -> None:
    """Insert ``prompt_row`` and a fresh queued assistant row under ``message_id``.

    The `turn` job the worker claims it by is inserted too.

    Flushes only, the caller commits. A concurrent open turn trips the partial
    unique index and raises ``ConflictError`` after a rollback.
    """
    if prompt_row.id is None:
        prompt_row.id = uuid.uuid4()
    db.add(prompt_row)
    _queue_reply(db, session, prompt_row.id, message_id)
    _flush_pending(db, session)


def _handover_turns(
    db: Session, session_id: uuid.UUID, document: Document, step_id: str
) -> int:
    """Count the handover steps up to ``step_id`` on main with no user message."""
    steps = document.branch(MAIN).step_ids
    if step_id not in steps:
        return 0
    chain = steps[: steps.index(step_id) + 1]
    written = set(
        db.scalars(
            select(AgentMessage.step_id).where(
                AgentMessage.session_id == session_id,
                AgentMessage.step_id.in_(chain),
                AgentMessage.role == "user",
            )
        )
    )
    turns = 0
    for held in reversed(chain):
        if document.step(held).received.via is not Via.NEXT or held in written:
            break
        turns += 1
    return turns


def queue_handover(
    db: Session,
    session: AgentSession,
    row: AgentMessage,
    *,
    line: Callable[[str], str],
) -> list[uuid.UUID]:
    """Queue the turn that opens the step ``row``'s turn moved the session to.

    Does nothing when the session is still on ``row``'s step, or when
    `MAX_HANDOVER_TURNS` handover turns already ran since the user last wrote.
    Otherwise queues an event row on the new step, carrying the handover note or
    ``line(source)``, and a reply to it. Flushes only, the caller commits. Returns
    the event and reply ids.
    """
    step_id = current_step(db, session.id)
    if step_id == row.step_id:
        return []
    document = chat_engine(db).open(str(session.id))
    if _handover_turns(db, session.id, document, row.step_id) >= MAX_HANDOVER_TURNS:
        return []
    note = document.step(step_id).received.note
    source = document.step(row.step_id).node_id
    text = note or line(source)
    event_row = AgentMessage(
        session_id=session.id,
        step_id=step_id,
        role="event",
        parts={"version": 1, "parts": [{"type": "text", "text": text}]},
    )
    reply_id = uuid.uuid4()
    open_spec(db, session, event_row, message_id=reply_id)
    return [event_row.id, reply_id]


def _flush_pending(db: Session, session: AgentSession) -> None:
    """Flush the pending rows.

    The open-turn index trips here when a concurrent turn won the race.
    """
    session.updated_at = utcnow()
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        msg = "A turn is already running in this session"
        raise ConflictError(msg) from exc


def _is_topic_opening(db: Session, session: AgentSession) -> bool:
    """Return whether the session is a fresh one created with a topic.

    That is the only state that may open on blank content.
    """
    if session.messages:
        return False
    engine_session = chat_engine(db).open(str(session.id))
    step = engine_session.step(engine_session.holder())
    return step.node_id == STUDY_ENTRY and bool(step.received.fields.get("topic"))


def open_interactive_turn(
    db: Session,
    session: AgentSession,
    content: str,
    message_id: uuid.UUID,
    context: MessageContext | None = None,
    answers: list[QuestionAnswer] | None = None,
) -> bool:
    """Validate and persist a chat message, ``start_turn``'s open step, always opening.

    Refuses a disabled assistant or a session already mid-turn. While a batch of
    questions is open the message answers it, a plain text covering the whole batch.
    """
    _require_ready(db)
    answers = answers or []
    if answers and any(m.status in OPEN_STATUSES for m in session.messages):
        msg = "A turn is already running in this session"
        raise ConflictError(msg)
    batch = open_batch(session, last_reply(session))
    if answers and batch is None:
        msg = "There are no open questions to answer"
        raise UnprocessableError(msg)

    if not content.strip() and not answers and not _is_topic_opening(db, session):
        msg = "content must not be blank"
        raise UnprocessableError(msg)

    if not session.messages and session.name == DEFAULT_SESSION_NAME:
        session.name = derive_title(content) or DEFAULT_SESSION_NAME

    parts: list[dict[str, Any]] = []
    if batch is not None:
        parts.extend(answer_parts(batch, answers, content))
    if content.strip():
        parts.append({"type": "text", "text": content})
    prompt_row = AgentMessage(
        session_id=session.id,
        step_id=current_step(db, session.id),
        role="user",
        parts={"version": 1, "parts": parts},
        context=context.model_dump() if context is not None else None,
    )
    open_spec(db, session, prompt_row, message_id=message_id)
    db.commit()
    return True


def open_regenerate_turn(
    db: Session, session: AgentSession, target_id: uuid.UUID, message_id: uuid.UUID
) -> bool:
    """Deactivate the last reply and queue a new reply to its prompt."""
    _require_ready(db)
    if any(m.status in OPEN_STATUSES for m in session.messages):
        msg = "A turn is already running in this session"
        raise ConflictError(msg)
    target = last_reply(session)
    if target is None or target.id != target_id or target.prompt_id is None:
        msg = "Only the last reply can be regenerated or switched"
        raise ConflictError(msg)
    prompt_row = last_prompt(session)
    if prompt_row is None:
        msg = "Only the last reply can be regenerated or switched"
        raise ConflictError(msg)
    if prompt_row.step_id != current_step(db, session.id):
        msg = "the session has moved on from this message's step"
        raise ConflictError(msg)

    # Flushed alone so the old row is inactive before the new one inserts.
    target.active = False
    db.flush()
    _queue_reply(db, session, prompt_row.id, message_id)
    _flush_pending(db, session)
    db.commit()
    return True


def open_fork_reply_turn(
    db: Session, copy: Callable[[], tuple[AgentSession, uuid.UUID]]
) -> tuple[AgentSession, uuid.UUID]:
    """Queue the reply a fork at a user message is waiting on.

    Flushes only, the caller commits.
    """
    _require_ready(db)
    branch, prompt_id = copy()
    message_id = uuid.uuid4()
    _queue_reply(db, branch, prompt_id, message_id)
    _flush_pending(db, branch)
    return branch, message_id


def _without_undo(parts: Any) -> Any:
    if not isinstance(parts, dict):
        return parts
    return {
        **parts,
        "parts": [
            {**p, "undoable": False} if p.get("type") == "change-card" else p
            for p in parts.get("parts", [])
        ],
    }


def copy_thread_message(
    old: AgentMessage,
    *,
    message_id: uuid.UUID,
    session_id: uuid.UUID,
    step_id: str,
    prompt_id: uuid.UUID | None,
    remap: Callable[[Any], Any],
) -> AgentMessage:
    """``old`` as an active row of a fork's step, ``remap`` applied to its JSON.

    The copy carries no turn record, so its change card offers no Undo.
    """
    return AgentMessage(
        id=message_id,
        session_id=session_id,
        step_id=step_id,
        role=old.role,
        prompt_id=prompt_id,
        active=True,
        parts=_without_undo(remap(old.parts)),
        context=remap(old.context),
        status=old.status,
        tree_sha=old.tree_sha,
        input_tokens=old.input_tokens,
        output_tokens=old.output_tokens,
        cache_read_tokens=old.cache_read_tokens,
        cache_write_tokens=old.cache_write_tokens,
        model_messages=remap(old.model_messages),
        compact_summary=old.compact_summary,
        created_at=old.created_at,
        completed_at=old.completed_at,
        parts_seq=old.parts_seq,
        failure=old.failure,
    )


OpenFn = Callable[[uuid.UUID], bool]


def start_turn(open_fn: OpenFn) -> uuid.UUID | None:
    """Open a turn, the one way every turn starts.

    ``open_fn`` commits the queued row and its job and reports whether it opened one.
    Returns the assistant message id, None when nothing opened.
    """
    message_id = uuid.uuid4()
    return message_id if open_fn(message_id) else None


def start_interactive_turn(
    db: Session,
    access: Access,
    session: AgentSession,
    content: str,
    *,
    context: MessageContext | None = None,
    answers: list[QuestionAnswer] | None = None,
) -> TurnStartedResponse:
    """Post a chat message and queue its turn."""
    require(access, ProjectRole.EDITOR)
    message_id = start_turn(
        partial(
            open_interactive_turn,
            db,
            session,
            content,
            context=context,
            answers=answers,
        )
    )
    assert message_id is not None  # noqa: S101 - an interactive turn always opens
    return TurnStartedResponse(message_id=message_id)


def start_regenerate_turn(
    db: Session, access: Access, session: AgentSession, message_id: uuid.UUID
) -> TurnStartedResponse:
    """Answer the session's last prompt again and queue the new reply's turn."""
    require(access, ProjectRole.EDITOR)
    new_id = start_turn(partial(open_regenerate_turn, db, session, message_id))
    assert new_id is not None  # noqa: S101 - a regenerate always opens
    return TurnStartedResponse(message_id=new_id)


__all__ = [
    "copy_thread_message",
    "open_fork_reply_turn",
    "open_interactive_turn",
    "open_regenerate_turn",
    "open_spec",
    "queue_handover",
    "start_interactive_turn",
    "start_regenerate_turn",
    "start_turn",
]
