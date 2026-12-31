"""A halt ends the turn in the runner: no further request, a notice, a valid history."""

from dataclasses import replace

import pytest
from pydantic_ai.messages import (
    ModelMessagesTypeAdapter,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pypsa_app.backend.services.assistant import turn_actions
from pypsa_app.backend.services.assistant.turn_sink import Failed, History, TextDelta
from pypsa_app.backend.services.assistant.turn_types import RecordedEntry
from tests.backend.agent.loop.helpers import _created, _exec_request
from tests.support.agent import call_delta, collect_events, of
from tests.support.agent_llm import patch_build_model
from tests.support.agent_services import stub_service

pytestmark = pytest.mark.usefixtures("rows")


async def test_a_halt_ends_the_turn_with_a_notice_and_a_valid_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_service(monkeypatch, turn_actions, "start_session_run", returns=_created("c"))
    requests: list[int] = []

    async def stream_model(messages, info: AgentInfo):
        requests.append(len(messages))
        if len(requests) == 1:
            yield call_delta("run_config", {"configfile": "config.yaml"})
        else:
            yield call_delta("list_networks", {})

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    turn = _exec_request()
    events = await collect_events(turn)

    assert requests == [1]
    assert not of(events, Failed)
    assert isinstance(events[-1], History)
    assert isinstance(events[-2], TextDelta)
    notice = events[-2].delta
    assert notice.startswith("Waiting on run c.")
    assert "monitor" not in notice

    stored = ModelMessagesTypeAdapter.validate_python(events[-1].messages)
    last_request, last_response = stored[-2], stored[-1]
    assert isinstance(last_request, ModelRequest)
    assert isinstance(last_request.parts[-1], ToolReturnPart)
    assert isinstance(last_response, ModelResponse)
    assert last_response.parts == [TextPart(content=notice)]

    seen: list[int] = []

    async def next_model(messages, info: AgentInfo):
        seen.append(len(messages))
        yield "Back."

    patch_build_model(monkeypatch, FunctionModel(stream_function=next_model))
    follow = replace(
        turn, prompt="and now?", history=[RecordedEntry(messages=events[-1].messages)]
    )
    again = await collect_events(follow)

    assert seen
    assert not of(again, Failed)
