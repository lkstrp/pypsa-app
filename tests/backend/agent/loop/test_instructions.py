"""The loop's SSE events: the instructions that reach the model request."""

from collections.abc import Awaitable, Callable
from dataclasses import replace

import pytest
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pypsa_app.backend.agent.knowledge_tools import card_index
from pypsa_app.backend.schemas.turn import (
    ArmedMonitor,
    MonitorContext,
)
from pypsa_app.backend.services.assistant.turn_input import TurnInput
from tests.backend.agent.loop.helpers import (
    ToolDef,
    _exec_request,
    _request,
    tool_defs,
)
from tests.support.agent import collect_events
from tests.support.agent_llm import patch_build_model
from tests.support.knowledge import fixture_knowledge


@pytest.fixture
def instructions_for(
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[[TurnInput], Awaitable[str]]:
    """Run one turn on a model that answers "ok" and return the instructions its
    first request carried."""

    async def run(request: TurnInput) -> str:
        received: list[str] = []

        async def stream_model(messages, info: AgentInfo):
            received.append(messages[-1].instructions)
            yield "ok"

        patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
        await collect_events(request)
        assert received
        return received[0]

    return run


async def test_card_index_is_byte_stable_across_turns_of_a_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tools and the card index close the cached prefix, so a second turn
    must not move either: same tool definitions in the same order, same text up
    to the end of the index."""
    seen: list[str] = []
    tools: list[list[ToolDef]] = []

    async def stream_model(messages, info: AgentInfo):
        seen.append(messages[-1].instructions)
        tools.append(tool_defs([*info.function_tools, *info.output_tools]))
        yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    for prompt in ("list my networks", "and the topics?"):
        await collect_events(replace(_request(prompt), knowledge=fixture_knowledge()))

    assert len(seen) == 2
    first_tools, second_tools = tools
    changed = next(
        (a[0] for a, b in zip(first_tools, second_tools, strict=False) if a != b),
        None,
    )
    assert changed is None, f"tool {changed!r} differs on the second turn"
    assert first_tools == second_tools, "the second turn offers other tools"
    first, second = seen
    block = card_index(fixture_knowledge())
    end = first.index(block) + len(block)
    assert second.index(block) + len(block) == end
    assert first[:end] == second[:end]


async def test_retrieval_discipline_reaches_the_model_request(
    instructions_for: Callable[[TurnInput], Awaitable[str]],
) -> None:
    instructions = await instructions_for(
        replace(_request(), knowledge=fixture_knowledge())
    )

    assert "Retrieval discipline" in instructions


async def test_root_instructions_reach_every_request(
    instructions_for: Callable[[TurnInput], Awaitable[str]],
) -> None:
    """The root prose is always on."""
    for request in (_request(), _exec_request()):
        assert "PyPSA study consultant" in await instructions_for(request)


@pytest.mark.parametrize(
    ("node_id", "offered"),
    [
        pytest.param("study_bundle", True, id="study-node"),
        # The study tools stay off the chat node, even with a project.
        pytest.param("chat", False, id="chat-node"),
    ],
)
async def test_study_instructions_reach_only_a_study_node(
    instructions_for: Callable[[TurnInput], Awaitable[str]],
    node_id: str,
    *,
    offered: bool,
) -> None:
    instructions = await instructions_for(_exec_request(node_id=node_id))

    assert ("check_study" in instructions) is offered
    assert ("submit_bundle" in instructions) is offered


async def test_monitor_instructions_reach_the_model_request(
    instructions_for: Callable[[TurnInput], Awaitable[str]],
) -> None:
    """The armed list and the settled notes both land in the model's
    instructions, in the wording `monitor_instructions` renders."""
    request = _request(
        monitors=MonitorContext(
            armed=[
                ArmedMonitor(
                    id="mon-1",
                    kind="run",
                    subject_id="run-1",
                    name="a.yaml",
                    started_at="2026-01-01T00:00:00",
                    deadline=None,
                ),
                ArmedMonitor(
                    id="mon-2",
                    kind="clone",
                    subject_id="project-1",
                    name="workflow clone",
                    started_at="2026-01-01T00:05:00",
                    deadline="2026-01-01T00:35:00",
                ),
            ],
            notes=["Monitor mon-3 on run b.yaml (run-2) cleared: CANCELLED."],
        )
    )

    instructions = await instructions_for(request)

    assert (
        "Armed monitors, already waking this session, never re-arm one "
        "(a listed live run allows one `get_run_status` read per turn):"
    ) in instructions
    # A monitor's own kind renders, not a word hardcoded regardless of it, so
    # a task monitor is never read as a run.
    assert "run a.yaml, id run-1, monitor mon-1" in instructions
    assert "armed 2026-01-01T00:00:00, deadline none" in instructions
    assert "clone workflow clone, id project-1, monitor mon-2" in instructions
    assert "armed 2026-01-01T00:05:00, deadline 2026-01-01T00:35:00" in instructions
    assert "Since your last turn:" in instructions
    assert "Monitor mon-3 on run b.yaml (run-2) cleared: CANCELLED." in instructions
