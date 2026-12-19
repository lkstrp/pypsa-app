"""The request prefix a turn sends: tool definitions, then instruction text.

The provider caches the prompt from its head, so a request whose tools or
instructions differ from the one before pays full price for the whole history
after the change. Every request of a turn is recorded at the model boundary
and compared part by part. `ALLOWED` is the one table of events that may move
the prefix and the parts each may move. Any other difference fails, so a new
tool gate or instruction part has to declare its effect here.
"""

import inspect
import json
from collections.abc import Sequence
from dataclasses import dataclass, replace

import pytest
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from pypsa_app.backend.agent import primary, study_tools
from pypsa_app.backend.agent.loop import turn_deps
from pypsa_app.backend.agent.runner import turn_events
from pypsa_app.backend.schemas.agent import MonitorResponse
from pypsa_app.backend.services.assistant import turn_actions
from pypsa_app.backend.services.assistant.graph import chat_graph
from pypsa_app.backend.services.assistant.results import AgentWorkflowClonedResponse
from pypsa_app.backend.services.assistant.turn_input import TurnInput
from pypsa_app.backend.services.assistant.turn_sink import Failed
from runner.calls._envstore import DisabledEnvs
from runner.calls._executor import LocalExecutor
from runner.calls._locks import WorkdirLocks
from runner.calls._runtime import CallSurface
from tests.backend.agent.loop.helpers import (
    MONITOR_ID,
    ToolDef,
    _created,
    _exec_request,
    tool_defs,
)
from tests.support.agent import chat_agent, chat_prose, of, run_context
from tests.support.agent_llm import patch_build_model
from tests.support.agent_services import STARTED, stub_service
from tests.support.knowledge import fixture_knowledge

_FAMILY_LABELS = {
    id(f.instructions): f"family:{f.toolset.id}" for f in primary.FAMILIES
}

# Event -> the diff keys it may produce between the request before it and the
# request after it. `None` (no event) allows nothing.
ALLOWED: dict[str, frozenset[str]] = {
    # The study family joins: its tools and text, the skill body and the study
    # part, and the `bundle_review` spawn tool, which needs study.
    "load_skill(study)": frozenset(
        {
            *(f"+tool:{name}" for name in study_tools.toolset.tools),
            "+tool:bundle_review",
            "+instr:family:study",
            "+instr:skill_instructions",
            "+instr:study_instructions",
        }
    ),
    # A halt strips every function tool and `ask`, and adds the halt line.
    # `-tool:*` means every function tool is gone, not some of them.
    "halt": frozenset({"-tool:*", "-out:ask", "+instr:halt_instructions"}),
    # A clone arms a monitor mid-turn, so the monitor part appears or grows.
    # The project part stays: `deps.project` is the turn's snapshot.
    "clone_workflow": frozenset(
        {"+instr:monitor_instructions", "~instr:monitor_instructions"}
    ),
}


@dataclass(frozen=True)
class Prefix:
    """What one model request carries ahead of the history."""

    function_tools: tuple[ToolDef, ...]
    output_tools: tuple[ToolDef, ...]
    instructions: tuple[tuple[str, str], ...]
    text: str = ""


def _signed(
    kind: str, a: Sequence[tuple[str, object]], b: Sequence[tuple[str, object]]
) -> set[str]:
    before, after = dict(a), dict(b)
    keys = {f"+{kind}:{k}" for k in after.keys() - before.keys()}
    keys |= {f"-{kind}:{k}" for k in before.keys() - after.keys()}
    keys |= {
        f"~{kind}:{k}" for k in before.keys() & after.keys() if before[k] != after[k]
    }
    return keys


def _order(kind: str, a: Sequence[ToolDef], b: Sequence[ToolDef]) -> set[str]:
    shared = {t[0] for t in a} & {t[0] for t in b}
    first = [t[0] for t in a if t[0] in shared]
    second = [t[0] for t in b if t[0] in shared]
    return {f"{kind}:order"} if first != second else set()


def prefix_diff(a: Prefix, b: Prefix) -> set[str]:
    """The signed keys of every part that differs from `a` to `b`."""

    def by_name(tools: Sequence[ToolDef]) -> list[tuple[str, object]]:
        return [(t[0], t[1:]) for t in tools]

    keys = _signed("tool", by_name(a.function_tools), by_name(b.function_tools))
    keys |= _order("tools", a.function_tools, b.function_tools)
    keys |= _signed("out", by_name(a.output_tools), by_name(b.output_tools))
    keys |= _order("outs", a.output_tools, b.output_tools)
    keys |= _signed("instr", a.instructions, b.instructions)
    if not keys and a.text != b.text:
        keys.add("~instr:joined-text")
    return keys


def assert_prefix_change(
    prefixes: Sequence[Prefix], i: int, j: int, event: str | None = None
) -> set[str]:
    """Fail when request `j` differs from request `i` beyond what `event` allows.

    Returns the diff keys, so a test can check the allowed ones still appear.
    """
    allowed = ALLOWED[event] if event is not None else frozenset()
    keys = prefix_diff(prefixes[i], prefixes[j])
    stripped = "-tool:*" in allowed and not prefixes[j].function_tools
    offending = sorted(
        k
        for k in keys
        if k not in allowed and not (stripped and k.startswith("-tool:"))
    )
    assert not offending, (
        f"prefix changed between requests {i} and {j} "
        f"beyond what {event or 'no event'} allows: {', '.join(offending)}"
    )
    return keys


def _chat_instructions() -> list:
    """The `chat` agent's instruction sources, in the order it sends them."""
    sources = chat_agent()._instructions
    return [getattr(source, "instruction", source) for source in sources]


async def _labelled_instructions(deps, info: AgentInfo) -> tuple[tuple[str, str], ...]:
    """The `chat` agent's instructions evaluated on the turn's deps, each part labelled,
    checked against the parts pydantic-ai hands the model."""
    ctx = run_context(deps)
    parts: list[tuple[str, str]] = []
    for render in _chat_instructions():
        content = render(ctx) if callable(render) else render
        if inspect.isawaitable(content):
            content = await content
        if not content:
            continue
        label = (
            "node:chat"
            if render == chat_prose()
            else _FAMILY_LABELS.get(
                id(render), getattr(render, "__name__", repr(render))
            )
        )
        parts.append((label, content))
    sent = [p.content for p in info.model_request_parameters.instruction_parts or []]
    assert [c for _, c in parts] == sent, "unattributed instruction part"
    return tuple(parts)


Step = tuple[str, dict] | str


async def record_turn(
    monkeypatch: pytest.MonkeyPatch, turn: TurnInput, script: Sequence[Step]
) -> list[Prefix]:
    """Run `turn`, answering request n with `script[n]` (a tool call or final
    text), and return the prefix of every request."""
    deps = turn_deps(
        turn, CallSurface(LocalExecutor("pixi", WorkdirLocks()), DisabledEnvs())
    )
    prefixes: list[Prefix] = []

    async def stream_model(messages, info: AgentInfo):
        prefixes.append(
            Prefix(
                function_tools=tuple(tool_defs(info.function_tools)),
                output_tools=tuple(tool_defs(info.output_tools)),
                instructions=await _labelled_instructions(deps, info),
                text=info.instructions or "",
            )
        )
        step = script[len(prefixes) - 1]
        if isinstance(step, str):
            yield step
        else:
            name, args = step
            yield {0: DeltaToolCall(name=name, json_args=json.dumps(args))}

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = [event async for event in turn_events(turn, deps)]

    assert not of(events, Failed)
    assert len(prefixes) == len(script)
    return prefixes


def _knowledge_turn(skills: list[str] | None = None) -> TurnInput:
    return replace(_exec_request(skills=skills), knowledge=fixture_knowledge())


LIST_TOPICS: Step = ("list_topics", {})
READ_CARD: Step = ("get_topic_card", {"topic_id": "alpha"})


@pytest.mark.parametrize("skills", [None, ["study"]], ids=["light", "study"])
async def test_an_ordinary_turn_sends_one_prefix(
    monkeypatch: pytest.MonkeyPatch, skills: list[str] | None
) -> None:
    prefixes = await record_turn(
        monkeypatch, _knowledge_turn(skills), [LIST_TOPICS, READ_CARD, "Done."]
    )

    for j in range(1, len(prefixes)):
        assert_prefix_change(prefixes, j - 1, j)
        assert prefixes[j].text == prefixes[0].text


async def test_a_skill_load_moves_only_the_study_parts_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    load = ("load_skill", {"skill": "study"})
    prefixes = await record_turn(
        monkeypatch, _knowledge_turn(), [LIST_TOPICS, load, READ_CARD, "Done."]
    )

    assert_prefix_change(prefixes, 0, 1)
    keys = assert_prefix_change(prefixes, 1, 2, "load_skill(study)")
    assert_prefix_change(prefixes, 2, 3)
    assert {
        "+instr:skill_instructions",
        "+tool:settle_spec",
        "+tool:submit_bundle",
        "+tool:check_study",
    } <= keys


def _stub_run_config(monkeypatch: pytest.MonkeyPatch) -> Step:
    stub_service(monkeypatch, turn_actions, "start_session_run", returns=_created("c"))
    return ("run_config", {"configfile": "config.yaml"})


def _stub_monitor(monkeypatch: pytest.MonkeyPatch) -> Step:
    subject = "11111111-1111-1111-1111-111111111111"
    armed = MonitorResponse(
        id=MONITOR_ID,
        kind="run",
        subject_id=subject,
        name="config.yaml",
        state="armed",
        started_at=STARTED,
    )
    stub_service(monkeypatch, turn_actions, "arm_session_monitor", returns=armed)
    return ("monitor", {"subject_id": subject})


@pytest.mark.parametrize("halting", [_stub_run_config, _stub_monitor])
async def test_a_halt_strips_the_tools_and_adds_only_the_halt_line(
    monkeypatch: pytest.MonkeyPatch, halting
) -> None:
    call = halting(monkeypatch)
    prefixes = await record_turn(
        monkeypatch, _knowledge_turn(), [LIST_TOPICS, call, "Dispatched."]
    )

    assert_prefix_change(prefixes, 0, 1)
    keys = assert_prefix_change(prefixes, 1, 2, "halt")
    assert prefixes[2].function_tools == ()
    assert "ask" not in {t[0] for t in prefixes[2].output_tools}
    assert "+instr:halt_instructions" in keys


async def test_a_clone_moves_only_the_monitor_part(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_service(
        monkeypatch,
        turn_actions,
        "clone_session_workflow",
        returns=AgentWorkflowClonedResponse(monitor_id=MONITOR_ID),
    )
    prefixes = await record_turn(
        monkeypatch,
        _knowledge_turn(),
        [("clone_workflow", {}), LIST_TOPICS, "Cloning."],
    )

    keys = assert_prefix_change(prefixes, 0, 1, "clone_workflow")
    assert_prefix_change(prefixes, 1, 2)
    assert keys & ALLOWED["clone_workflow"]


def _prefix(
    tools: Sequence[ToolDef] = (), instructions: Sequence[tuple[str, str]] = ()
) -> Prefix:
    return Prefix(tuple(tools), (("ask", "", "{}"),), tuple(instructions))


def test_chat_instructions_are_the_prose_then_families_then_the_shared_tail() -> None:
    chat_tools = chat_graph().node("chat").tools
    expected = [
        chat_prose(),
        *(f.instructions for f in primary.FAMILIES if f.toolset.id in chat_tools),
        *primary.SHARED_INSTRUCTIONS,
    ]

    assert _chat_instructions() == expected


def test_prefix_diff_names_the_part_that_changed() -> None:
    x, y = ("x", "reads x", "{}"), ("y", "reads y", "{}")
    base = _prefix([x, y], [("primary_instructions", "p")])

    assert prefix_diff(
        base, _prefix([("x", "reads x!", "{}"), y], base.instructions)
    ) == {"~tool:x"}
    assert prefix_diff(base, _prefix([y], base.instructions)) == {"-tool:x"}
    assert prefix_diff(base, _prefix([x, y], [("primary_instructions", "q")])) == {
        "~instr:primary_instructions"
    }
    assert prefix_diff(base, _prefix([y, x], base.instructions)) == {"tools:order"}

    with pytest.raises(AssertionError) as failure:
        assert_prefix_change([base, _prefix([y], base.instructions)], 0, 1)
    message = str(failure.value)
    assert "-tool:x" in message
    assert "requests 0 and 1" in message
