"""The `draft_feedback` tool: a card from the turn's own data, never a send."""

import json
import uuid

import pytest
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from pypsa_app.backend.errors import ForbiddenError
from pypsa_app.backend.schemas.agent import FeedbackDraftPart
from pypsa_app.backend.schemas.feedback import TOOL_CALLS_MAX
from pypsa_app.backend.services.assistant import turn_actions
from pypsa_app.backend.services.assistant.turn_sink import NewPart, TextDelta
from tests.backend.agent.loop.helpers import CHAT, PROJECT_ID, SESSION_ID, USER_ID
from tests.support.agent import collect_events, exec_turn, of
from tests.support.agent_llm import patch_build_model
from tests.support.agent_services import stub_service

pytestmark = pytest.mark.usefixtures("rows")

_FAILED_CALL = "call-run-1"
_DETAIL = "Backend exploded"
_MESSAGE_ID = uuid.UUID("00000000-0000-0000-0000-000000001546")


def _drafts(events: list) -> list[FeedbackDraftPart]:
    return [
        e.part for e in of(events, NewPart) if isinstance(e.part, FeedbackDraftPart)
    ]


async def _turn(
    monkeypatch: pytest.MonkeyPatch, draft_args: dict, retries: list[str]
) -> list:
    stub_service(
        monkeypatch, turn_actions, "start_session_run", raises=ForbiddenError(_DETAIL)
    )

    async def stream_model(messages, info: AgentInfo):
        step = len(messages)
        if step == 1:
            args = json.dumps({"configfile": "config.yaml"})
            yield {
                0: DeltaToolCall(
                    name="run_config", json_args=args, tool_call_id=_FAILED_CALL
                )
            }
        elif step == 3:
            yield {
                0: DeltaToolCall(
                    name="draft_feedback", json_args=json.dumps(draft_args)
                )
            }
        else:
            last = messages[-1].parts[0]
            if (
                step == 5
                and hasattr(last, "content")
                and not isinstance(last.content, dict)
            ):
                retries.append(str(last.content))
            yield "I drafted a report for you."

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    return await collect_events(
        exec_turn(
            session_id=SESSION_ID,
            user_id=USER_ID,
            project_id=PROJECT_ID,
            model=CHAT,
            feedback_enabled=True,
            message_id=_MESSAGE_ID,
        )
    )


async def test_draft_feedback_adds_a_card_with_the_named_calls_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    args = {
        "kind": "bug",
        "comment": "Starting a run failed.",
        "tool_call_ids": [_FAILED_CALL],
    }
    events = await _turn(monkeypatch, args, [])

    (draft,) = _drafts(events)
    assert draft.kind == "bug"
    assert draft.comment == "Starting a run failed."
    assert draft.id
    assert str(draft.context.message_id) == str(_MESSAGE_ID)
    (call,) = draft.context.tool_calls
    assert call.name == "run_config"
    assert json.loads(call.args) == {"configfile": "config.yaml"}
    assert call.error is not None
    assert _DETAIL in call.error
    assert any("I drafted a report" in e.delta for e in of(events, TextDelta))


async def test_an_unknown_call_id_gets_a_retry_and_no_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    args = {"kind": "bug", "comment": "x", "tool_call_ids": ["nope"]}
    retries: list[str] = []
    events = await _turn(monkeypatch, args, retries)

    assert not _drafts(events)
    assert any("nope" in r for r in retries)


async def test_more_call_ids_than_the_cap_get_a_retry_and_no_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = [_FAILED_CALL] * (TOOL_CALLS_MAX + 1)
    args = {"kind": "bug", "comment": "x", "tool_call_ids": ids}
    retries: list[str] = []
    events = await _turn(monkeypatch, args, retries)

    assert not _drafts(events)
    assert any(f"at most {TOOL_CALLS_MAX}" in r for r in retries)
