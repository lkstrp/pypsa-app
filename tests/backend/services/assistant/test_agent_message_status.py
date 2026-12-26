"""The guarded message status writer."""

import contextlib

from sqlalchemy.orm import Session

from pypsa_app.backend.models import (
    OPEN_STATUSES,
    AgentMessage,
    AgentSession,
    MessageStatus,
    Project,
)
from pypsa_app.backend.schemas.agent import (
    AgentMessageParts,
    ChangeCardPart,
    TextPart,
)
from pypsa_app.backend.services.assistant.status import settle_message
from tests.support.users import add_project, add_user


def _message(db: Session, status: MessageStatus) -> AgentMessage:
    user = add_user(db)
    project: Project = add_project(db, user)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.flush()
    message = AgentMessage(
        session_id=session.id,
        role="assistant",
        parts={},
        status=status,
    )
    db.add(message)
    db.commit()
    return message


def test_settle_message_wins_from_streaming(engine_db: Session) -> None:
    message = _message(engine_db, MessageStatus.STREAMING)

    won = settle_message(
        engine_db, message.id, MessageStatus.COMPLETE, input_tokens=7, parts={"v": 1}
    )
    engine_db.commit()

    assert won is True
    engine_db.refresh(message)
    assert message.status == MessageStatus.COMPLETE
    assert message.completed_at is not None
    assert message.input_tokens == 7
    assert message.parts == {"v": 1}


def test_a_settled_message_never_changes(engine_db: Session) -> None:
    for settled in (
        MessageStatus.COMPLETE,
        MessageStatus.ERROR,
        MessageStatus.CANCELLED,
        MessageStatus.INTERRUPTED,
    ):
        message = _message(engine_db, settled)

        won = settle_message(
            engine_db, message.id, MessageStatus.ERROR, input_tokens=7, parts={"v": 1}
        )
        engine_db.commit()

        engine_db.refresh(message)
        assert (won, message.status) == (False, settled)
        assert message.completed_at is None
        assert message.input_tokens is None
        assert message.parts == {}


def test_an_open_status_is_no_settle_target(engine_db: Session) -> None:
    message = _message(engine_db, MessageStatus.STREAMING)

    taken = []
    for target in sorted(OPEN_STATUSES):
        with contextlib.suppress(ValueError):
            taken.append((target, settle_message(engine_db, message.id, target)))
    assert taken == []


def test_settle_message_wins_from_queued(engine_db: Session) -> None:
    message = _message(engine_db, MessageStatus.QUEUED)

    assert settle_message(engine_db, message.id, MessageStatus.ERROR) is True


def test_a_stopped_message_keeps_its_change_card_undoable_and_not_live(
    engine_db: Session,
) -> None:
    text = TextPart(type="text", text="hi")
    for to in (MessageStatus.INTERRUPTED, MessageStatus.CANCELLED):
        message = _message(engine_db, MessageStatus.STREAMING)
        message.parts = AgentMessageParts(
            parts=[text, ChangeCardPart(type="change-card", files=[], live=True)]
        ).model_dump(mode="json")
        engine_db.commit()

        assert settle_message(engine_db, message.id, to) is True
        engine_db.commit()

        engine_db.refresh(message)
        kept, card = AgentMessageParts.model_validate(message.parts).parts
        assert kept == text
        assert isinstance(card, ChangeCardPart)
        assert (to, card.live, card.undoable) == (to, False, True)
