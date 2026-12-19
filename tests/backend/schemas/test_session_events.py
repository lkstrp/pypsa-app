"""The session stream's wire vocabulary, the failure column and the view shapes."""

import typing
import uuid
from datetime import UTC, datetime

import pytest
from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from pypsa_app.backend.models import AgentMessage, MessageStatus
from pypsa_app.backend.schemas.agent import (
    AgentMessageParts,
    AgentMessageResponse,
    AgentSessionSummary,
    AgentSessionView,
    MessageFailure,
    MonitorResponse,
    TextPart,
)
from pypsa_app.backend.schemas.cost import CostBlock
from pypsa_app.backend.schemas.session_events import (
    WIRE_FRAME,
    MessageFrame,
    MonitorsFrame,
    PartFrame,
    ProjectFrame,
    SessionFrame,
    TextDeltaFrame,
    ToolResultFrame,
    WireFrame,
)
from pypsa_app.backend.services.assistant.node_models import summaries
from tests.support.agent import queue_turn
from tests.support.agent_llm import seed_agent_models
from tests.support.agent_monitors import add_session
from tests.support.users import add_project, add_user

_PART = TextPart(type="text", text="hi")
_NOW = datetime(2026, 1, 1, tzinfo=UTC)
_MESSAGE_ID = uuid.UUID(int=1)


def _message(**fields: object) -> AgentMessageResponse:
    base: dict[str, object] = {
        "id": _MESSAGE_ID,
        "role": "assistant",
        "parts": AgentMessageParts(parts=[_PART]),
        "status": MessageStatus.COMPLETE,
        "created_at": _NOW,
        "parts_seq": "1700000000000-3",
        "active": True,
    }
    return AgentMessageResponse(**{**base, **fields})


def _monitor() -> MonitorResponse:
    return MonitorResponse(
        id=uuid.UUID(int=2),
        kind="run",
        subject_id=uuid.UUID(int=3),
        name="a.yaml",
        state="armed",
        started_at=_NOW,
    )


FRAMES: list[BaseModel] = [
    MessageFrame(message=_message()),
    TextDeltaFrame(message_id=_MESSAGE_ID, delta="a"),
    PartFrame(message_id=_MESSAGE_ID, index=2, part=_PART),
    ToolResultFrame(
        message_id=_MESSAGE_ID, id="t1", summary="ok", touched=["runs", "workdir"]
    ),
    SessionFrame(name="s", study=True),
    ProjectFrame(project_id=uuid.UUID(int=4), name="p"),
    MonitorsFrame(monitors=[_monitor()]),
]


@pytest.mark.parametrize("frame", FRAMES, ids=lambda f: type(f).__name__)
def test_frame_round_trips_through_the_union(frame: BaseModel) -> None:
    parsed = WIRE_FRAME.validate_json(frame.model_dump_json())
    assert parsed == frame
    assert type(parsed) is type(frame)


def test_every_frame_class_is_covered() -> None:
    union = typing.get_args(WireFrame.__value__)[0]
    assert {type(f) for f in FRAMES} == set(typing.get_args(union))


def test_unknown_event_is_rejected() -> None:
    with pytest.raises(ValidationError):
        WIRE_FRAME.validate_json('{"event": "nope"}')


def test_message_response_serialises_failure_and_parts_seq() -> None:
    failure = MessageFailure(kind="provider", message="boom", status=502)
    body = _message(status=MessageStatus.ERROR, failure=failure).model_dump(mode="json")
    assert body["failure"] == {"kind": "provider", "message": "boom", "status": 502}
    assert body["parts_seq"] == "1700000000000-3"
    assert body["active"] is True
    assert _message().model_dump(mode="json")["failure"] is None


def test_message_response_carries_the_prompt_id_of_a_reply(engine_db: Session) -> None:
    user = add_user(engine_db)
    project = add_project(engine_db, user)
    session = add_session(engine_db, user, project)
    reply = queue_turn(engine_db, session)
    prompt_row = engine_db.get(AgentMessage, reply.prompt_id)
    assert prompt_row is not None

    reply_body = AgentMessageResponse.model_validate(reply).model_dump(mode="json")
    prompt_body = AgentMessageResponse.model_validate(prompt_row).model_dump(
        mode="json"
    )

    assert reply_body["prompt_id"] == str(prompt_row.id)
    assert prompt_body["prompt_id"] is None


def test_session_view_carries_the_study_flag_and_no_live_message() -> None:
    view = AgentSessionView(
        id=uuid.UUID(int=5),
        name="s",
        node_models={"chat": "m"},
        project_id=uuid.UUID(int=4),
        study=True,
        created_at=_NOW,
        updated_at=_NOW,
        monitors=[_monitor()],
        messages=[_message()],
        cost=CostBlock(amount=0, currency="EUR", unpriced=[]),
        seq="0-0",
    )
    assert view.study is True
    assert "live_message_id" not in view.model_dump()


def test_session_summary_validates_a_session_row(engine_db: Session) -> None:
    user = add_user(engine_db)
    project = add_project(engine_db, user)
    session = add_session(engine_db, user, project)
    seed_agent_models(engine_db, "m")

    summary = summaries(engine_db, [session], AgentSessionSummary)[0]

    assert (summary.id, summary.project_id, summary.node_models) == (
        session.id,
        project.id,
        dict.fromkeys(
            (
                "bundle_review",
                "chat",
                "diagnosis",
                "study_bundle",
                "study_results",
                "study_scope",
            ),
            "m",
        ),
    )
    assert summary.updated_at == session.updated_at
    assert "monitors" not in AgentSessionSummary.model_fields
