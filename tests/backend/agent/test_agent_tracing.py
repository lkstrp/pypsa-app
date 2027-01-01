"""Turn tracing: one `turn` span per reply, gated on the OTLP endpoint env var.

Driven at the turn-loop seam with an in-memory exporter. `Agent.instrument_all` is
process-global, so the autouse fixture resets it and the telemetry singleton around
every test.
"""

import json
import logging
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode, get_current_span
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.toolsets import FunctionToolset
from sqlalchemy.orm import Session

from contextgraph import load_graph
from pypsa_app.backend.observability import telemetry
from pypsa_app.backend.services.assistant.turn_input import TurnInput
from pypsa_app.backend.services.assistant.turn_sink import Failed, History
from pypsa_app.backend.services.assistant.turn_types import ModelConfig
from pypsa_app.backend.settings import install_overrides
from tests.backend.agent.loop.helpers import _exec_request, _stub_networks
from tests.support.agent import collect_events, make_turn, of
from tests.support.agent_llm import patch_build_model
from tests.support.credit import OVERDRAWN, add_credit, pay_call
from tests.support.next_graph import PROBE, World
from tests.support.settings import settings_override
from tests.support.tracing import finished, fresh_telemetry, tracing

SPAWN_FIXTURE = Path(__file__).parents[2] / "fixtures" / "graph" / "spawn"

_fresh_telemetry = pytest.fixture(autouse=True)(fresh_telemetry)

SESSION_ID = uuid.uuid4()
MESSAGE_ID = uuid.uuid4()


def _request(
    prompt: str = "list my networks", *, feedback_enabled: bool = False
) -> TurnInput:
    return make_turn(
        session_id=SESSION_ID,
        message_id=MESSAGE_ID,
        prompt=prompt,
        feedback_enabled=feedback_enabled,
        model=ModelConfig(
            model="claude-sonnet-4-5",
            api_key="k",
            base_url="https://api.anthropic.com/v1/",
        ),
    )


async def _drain(request: TurnInput) -> list[tuple[str, dict]]:
    return await collect_events(request)


def _by_name(spans: list[ReadableSpan], name: str) -> ReadableSpan:
    return next(s for s in spans if s.name == name)


def _parents(span: ReadableSpan) -> int | None:
    return span.parent.span_id if span.parent is not None else None


def _has_ancestor(span: ReadableSpan, ancestor: ReadableSpan, spans) -> bool:
    """Walk parent span ids up to the root, looking for `ancestor`."""
    by_id = {s.context.span_id: s for s in spans}
    current = span
    while current.parent is not None:
        parent = by_id.get(current.parent.span_id)
        if parent is None:
            return False
        if parent.context.span_id == ancestor.context.span_id:
            return True
        current = parent
    return False


def _text_reply(messages: list, info: AgentInfo) -> ModelResponse:
    return ModelResponse(parts=[TextPart("hi")])


async def _text_stream(messages: list, info: AgentInfo):
    yield "hi"


async def test_configured_turn_emits_one_turn_span_with_correlation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exporter = tracing("content")
    patch_build_model(
        monkeypatch, FunctionModel(_text_reply, stream_function=_text_stream)
    )
    await _drain(_request())
    spans = finished(exporter)
    turns = [s for s in spans if s.name == telemetry.TURN_SPAN_NAME]
    assert len(turns) == 1
    turn = turns[0]
    assert turn.attributes[telemetry.ATTR_SESSION_ID] == str(SESSION_ID)
    assert turn.attributes[telemetry.ATTR_MESSAGE_ID] == str(MESSAGE_ID)


async def test_pydantic_ai_spans_nest_under_the_turn_span(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exporter = tracing("content")
    patch_build_model(
        monkeypatch, FunctionModel(_text_reply, stream_function=_text_stream)
    )
    await _drain(_request())
    spans = finished(exporter)
    turn = _by_name(spans, telemetry.TURN_SPAN_NAME)
    others = [s for s in spans if s.context.span_id != turn.context.span_id]
    assert others
    assert all(_has_ancestor(s, turn, spans) for s in others)
    names = {s.name for s in spans}
    assert "invoke_agent chat" in names
    assert any(n.startswith("chat ") for n in names)


async def test_chat_span_carries_content_and_request_parameters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exporter = tracing("content")
    patch_build_model(
        monkeypatch, FunctionModel(_text_reply, stream_function=_text_stream)
    )
    await _drain(_request())
    spans = finished(exporter)
    chat = next(s for s in spans if s.name.startswith("chat "))
    assert "gen_ai.system_instructions" in chat.attributes
    assert "gen_ai.tool.definitions" in chat.attributes


async def test_model_runs_inside_a_recording_span_sharing_the_turn_trace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exporter = tracing("content")
    captured: dict = {}

    async def capturing(messages, info: AgentInfo) -> AsyncIterator[str]:
        span = get_current_span()
        captured["recording"] = span.is_recording()
        captured["trace_id"] = span.get_span_context().trace_id
        yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=capturing))
    await _drain(_request())

    spans = finished(exporter)
    turn = _by_name(spans, telemetry.TURN_SPAN_NAME)
    assert captured["recording"] is True
    assert captured["trace_id"] == turn.context.trace_id


async def test_raising_model_marks_turn_span_error_and_stream_still_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exporter = tracing("content")

    async def boom(messages, info: AgentInfo) -> AsyncIterator[str]:
        msg = "rate limited"
        raise RuntimeError(msg)
        yield ""  # pragma: no cover - keeps this an async generator

    patch_build_model(monkeypatch, FunctionModel(stream_function=boom))
    events = await _drain(_request())

    assert isinstance(events[-1], Failed)
    spans = finished(exporter)
    turn = _by_name(spans, telemetry.TURN_SPAN_NAME)
    assert turn.status.status_code == StatusCode.ERROR


async def test_budget_stop_marks_the_turn_span_with_its_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The runner catches the budget stop inside the run, so no pydantic-ai span errors.
    exporter = tracing()
    _stub_networks(monkeypatch)
    settings_override(agent={"tool_call_budget": 2})

    async def stream_model(messages, info: AgentInfo):
        yield {0: DeltaToolCall(name="list_networks", json_args="{}")}

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await _drain(_exec_request())

    assert of(events, Failed)[0].failure.kind == "budget"
    turn = _by_name(finished(exporter), telemetry.TURN_SPAN_NAME)
    assert turn.status.status_code == StatusCode.ERROR
    assert turn.status.description == (
        "UsageLimitExceeded: Tool-call budget of 2 exhausted for this turn"
    )
    assert turn.attributes[telemetry.ATTR_FAILURE_KIND] == "budget"


async def test_env_unset_configures_nothing_and_leaves_no_recording_span(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert telemetry.configure() is None
    captured: dict = {}

    async def capturing(messages, info: AgentInfo) -> AsyncIterator[str]:
        captured["recording"] = get_current_span().is_recording()
        yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=capturing))
    events = await _drain(_request())

    assert isinstance(events[-1], History)
    assert captured["recording"] is False


async def test_endpoint_set_decides_once_and_returns_the_same_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:4318")
    telemetry.reset()
    provider = telemetry.configure(level="content")
    assert provider is not None
    assert telemetry.configure() is provider


async def test_reset_then_reconfigure_routes_spans_to_the_new_exporter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = InMemorySpanExporter()
    telemetry.configure(exporter=first, level="content")
    telemetry.reset()
    second = InMemorySpanExporter()
    telemetry.configure(exporter=second, level="content")
    patch_build_model(
        monkeypatch, FunctionModel(_text_reply, stream_function=_text_stream)
    )
    await _drain(_request())
    telemetry.configure().force_flush()
    assert not first.get_finished_spans()
    assert any(s.name == telemetry.TURN_SPAN_NAME for s in second.get_finished_spans())


PROMPT_MARK = "PROMPT-MARK-7f3a"
ARG_MARK = "ARG-MARK-91bc"
REPLY_MARK = "REPLY-MARK-c04d"
ERROR_MARK = "ERROR-MARK-5e21"
RETRY_MARK = "RETRY-MARK-2d6a"
TOOL = "describe_network"


def _calls_then_replies(tool: str, args: dict[str, Any]) -> FunctionModel:
    """A model that calls `tool` once, then replies."""

    def reply(messages: list, info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            call = ToolCallPart(tool, args, tool_call_id="c1")
            return ModelResponse(parts=[call])
        return ModelResponse(parts=[TextPart(REPLY_MARK)])

    async def stream(messages: list, info: AgentInfo):
        if len(messages) == 1:
            yield {
                0: DeltaToolCall(
                    name=tool, json_args=json.dumps(args), tool_call_id="c1"
                )
            }
        else:
            yield REPLY_MARK

    return FunctionModel(reply, stream_function=stream)


def _leaked(spans: list[ReadableSpan]) -> str:
    """Every name, status, attribute and event of every span, as one string."""
    out = []
    for s in spans:
        out.append(s.name)
        out.append(json.dumps(dict(s.attributes or {}), default=str))
        out.append(str(s.status.description))
        for ev in s.events:
            out.append(ev.name)
            out.append(json.dumps(dict(ev.attributes or {}), default=str))
    return "\n".join(out)


async def _marked_turn(
    monkeypatch: pytest.MonkeyPatch,
    level: str,
    salt: str = "salt-a",
    model: FunctionModel | None = None,
    *,
    feedback_enabled: bool = False,
) -> tuple[list[ReadableSpan], TurnInput]:
    install_overrides(infra={"telemetry_level": level, "telemetry_salt": salt})
    exporter = tracing(level)
    patch_build_model(
        monkeypatch, model or _calls_then_replies(TOOL, {"path": ARG_MARK})
    )
    request = _request(prompt=PROMPT_MARK, feedback_enabled=feedback_enabled)
    await _drain(request)
    return finished(exporter), request


async def test_metadata_level_drops_content_and_keeps_names_counts_and_hashes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spans, request = await _marked_turn(monkeypatch, "metadata")
    leaked = _leaked(spans)
    for mark in (PROMPT_MARK, ARG_MARK, REPLY_MARK):
        assert mark not in leaked
    tool_spans = [s for s in spans if s.attributes.get("gen_ai.tool.name") == TOOL]
    assert tool_spans
    assert any("gen_ai.usage.input_tokens" in (s.attributes or {}) for s in spans)
    turn = _by_name(spans, telemetry.TURN_SPAN_NAME)
    user_hash = turn.attributes[telemetry.ATTR_USER_HASH]
    project_hash = turn.attributes[telemetry.ATTR_PROJECT_HASH]
    assert user_hash == telemetry.hash_id(request.user_id)
    assert project_hash == telemetry.hash_id(request.project_id)
    assert str(request.user_id) not in leaked
    assert str(request.project_id) not in leaked
    assert turn.attributes[telemetry.ATTR_SESSION_ID] == str(SESSION_ID)


async def test_metadata_level_drops_a_tool_retry_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # An unknown call id makes the tool answer with a retry that quotes it.
    model = _calls_then_replies(
        "draft_feedback",
        {"kind": "bug", "comment": "c", "tool_call_ids": [RETRY_MARK]},
    )

    spans, _request_sent = await _marked_turn(
        monkeypatch, "metadata", model=model, feedback_enabled=True
    )

    failed = [e for s in spans for e in s.events if e.name == "exception"]
    assert [e.attributes["exception.type"] for e in failed] == [
        "pydantic_ai.exceptions.ToolRetryError"
    ]
    assert RETRY_MARK not in _leaked(spans)


@pytest.mark.parametrize("paid_from", [1, 2], ids=["assistant", "helper"])
async def test_metadata_level_names_no_balance_on_a_credit_stop(
    engine_db: Session, monkeypatch: pytest.MonkeyPatch, paid_from: int
) -> None:
    """The call that empties the wallet is the assistant's first or the helper's."""
    family = SimpleNamespace(
        toolset=FunctionToolset(id="look"),
        available=lambda _deps: True,
        instructions=lambda _ctx: None,
    )
    world = World(
        engine_db,
        load_graph(SPAWN_FIXTURE),
        monkeypatch,
        start="chat",
        families=(family,),
    )
    settings_override(billing={"enabled": True})
    turn = world.turn(node_id="chat")
    add_credit(engine_db, turn.user_id)
    exporter = tracing("metadata")

    def pay() -> None:
        if len(PROBE.requests) == paid_from:
            pay_call(turn.user_id)

    PROBE.reset()
    PROBE.plan = [("helper", {"topic": "wind"})]
    PROBE.on_request = pay
    try:
        events = await world.run(turn)
        requests = len(PROBE.requests)
    finally:
        PROBE.reset()

    assert requests == paid_from
    [failed] = of(events, Failed)
    assert OVERDRAWN in failed.failure.message
    spans = finished(exporter)
    assert OVERDRAWN not in _leaked(spans)
    turn_span = _by_name(spans, telemetry.TURN_SPAN_NAME)
    assert turn_span.status.description == (
        "UsageLimitExceeded: Credit exhausted for this turn"
    )


async def test_content_level_exports_content_and_hashes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spans, request = await _marked_turn(monkeypatch, "content")
    leaked = _leaked(spans)
    for mark in (PROMPT_MARK, ARG_MARK, REPLY_MARK):
        assert mark in leaked
    turn = _by_name(spans, telemetry.TURN_SPAN_NAME)
    assert turn.attributes[telemetry.ATTR_USER_HASH] == telemetry.hash_id(
        request.user_id
    )
    assert turn.attributes[telemetry.ATTR_PROJECT_HASH] == telemetry.hash_id(
        request.project_id
    )


async def test_off_level_configures_nothing_whatever_the_endpoint_or_exporter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:4318")
    assert telemetry.configure() is None
    telemetry.reset()
    exporter = InMemorySpanExporter()
    assert telemetry.configure(exporter=exporter, level="off") is None
    captured: dict = {}

    async def capturing(messages, info: AgentInfo) -> AsyncIterator[str]:
        captured["recording"] = get_current_span().is_recording()
        yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=capturing))
    await _drain(_request())
    assert captured["recording"] is False
    assert not exporter.get_finished_spans()


def test_a_changed_salt_changes_the_hash() -> None:
    value = uuid.uuid4()
    install_overrides(infra={"telemetry_level": "metadata", "telemetry_salt": "one"})
    first = telemetry.hash_id(value)
    install_overrides(infra={"telemetry_salt": "two"})
    assert telemetry.hash_id(value) != first
    assert len(first) == 32
    assert first != str(value)


async def test_metadata_error_records_only_the_exception_type(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_overrides(infra={"telemetry_level": "metadata", "telemetry_salt": "s"})
    exporter = tracing()

    async def boom(messages, info: AgentInfo) -> AsyncIterator[str]:
        raise RuntimeError(ERROR_MARK)
        yield ""  # pragma: no cover - keeps this an async generator

    patch_build_model(monkeypatch, FunctionModel(stream_function=boom))
    await _drain(_request())
    spans = finished(exporter)
    turn = _by_name(spans, telemetry.TURN_SPAN_NAME)
    assert turn.status.status_code == StatusCode.ERROR
    assert turn.status.description is None
    assert ERROR_MARK not in _leaked(spans)
    event = next(e for e in turn.events if e.name == "exception")
    assert dict(event.attributes) == {"exception.type": "RuntimeError"}


def test_metadata_failing_role_span_exports_no_message() -> None:
    install_overrides(infra={"telemetry_level": "metadata", "telemetry_salt": "s"})
    exporter = tracing()

    with pytest.raises(ValueError, match=ERROR_MARK), telemetry.role_span("title"):
        raise ValueError(ERROR_MARK)

    spans = finished(exporter)
    span = _by_name(spans, "title")
    assert span.status.status_code == StatusCode.ERROR
    assert span.status.description is None
    assert ERROR_MARK not in _leaked(spans)
    event = next(e for e in span.events if e.name == "exception")
    assert dict(event.attributes) == {"exception.type": "ValueError"}


def test_content_failing_role_span_records_the_exception() -> None:
    install_overrides(infra={"telemetry_level": "content", "telemetry_salt": "s"})
    exporter = tracing("content")

    with pytest.raises(ValueError, match=ERROR_MARK), telemetry.role_span("title"):
        raise ValueError(ERROR_MARK)

    span = _by_name(finished(exporter), "title")
    assert span.status.status_code == StatusCode.ERROR
    event = next(e for e in span.events if e.name == "exception")
    assert event.attributes["exception.message"] == ERROR_MARK


async def _turn_attributes(
    monkeypatch: pytest.MonkeyPatch, level: str, **fields
) -> dict:
    exporter = tracing(level)
    patch_build_model(
        monkeypatch, FunctionModel(_text_reply, stream_function=_text_stream)
    )
    await _drain(make_turn(model=_request().model, **fields))
    spans = finished(exporter)
    return dict(_by_name(spans, telemetry.TURN_SPAN_NAME).attributes)


@pytest.mark.parametrize(
    ("fields", "kind"),
    [
        pytest.param({}, "user", id="user"),
        pytest.param({"prompt_kind": "event"}, "event", id="event"),
    ],
)
async def test_content_turn_span_marks_the_prompt_kind(
    monkeypatch: pytest.MonkeyPatch, fields: dict, kind: str
) -> None:
    attrs = await _turn_attributes(monkeypatch, "content", **fields)
    assert attrs[telemetry.ATTR_PROMPT_KIND] == kind
    assert json.loads(attrs[telemetry.ATTR_ANSWERS]) == []


async def test_content_turn_span_carries_answers_with_other(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers = [
        {"question_id": "q1", "key": "region", "values": ["EU", "mine"], "other": True}
    ]
    attrs = await _turn_attributes(
        monkeypatch,
        "content",
        prompt_kind="answers",
        answers=answers,
        own_words="Use 2013.",
    )
    assert attrs[telemetry.ATTR_PROMPT_KIND] == "answers"
    assert json.loads(attrs[telemetry.ATTR_ANSWERS]) == answers
    assert attrs[telemetry.ATTR_OWN_WORDS] == "Use 2013."


async def test_metadata_turn_span_omits_prompt_kind_answers_and_own_words(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attrs = await _turn_attributes(
        monkeypatch,
        "metadata",
        prompt_kind="answers",
        answers=[{"key": "k", "values": [], "other": False}],
        own_words="Use 2013.",
    )
    assert telemetry.ATTR_PROMPT_KIND not in attrs
    assert telemetry.ATTR_ANSWERS not in attrs
    assert telemetry.ATTR_OWN_WORDS not in attrs


def _walk(**overrides: object) -> telemetry.StepWalk:
    fields: dict = {
        "session_id": "s",
        "node_id": "diagnosis",
        "step_id": "st",
        "branch_id": "b",
        "via": "spawn",
        "entered_from": "st0",
        "status": "done",
        "graph_hash": "h",
        "facts": {"specs_ready": False, "count": 2, "names": ["a", "b"], "gone": None},
        "blocking": True,
        "outcome": "fixed",
        "received": {"goal": ERROR_MARK},
        "received_note": "note in",
        "report": {"summary": "x"},
        "report_note": "note out",
        "values": {},
    }
    return telemetry.StepWalk(**(fields | overrides))


_SKELETON = {
    "pypsa_app.node_id": "diagnosis",
    "pypsa_app.step_id": "st",
    "pypsa_app.branch_id": "b",
    "pypsa_app.step_via": "spawn",
    "pypsa_app.step_from": "st0",
    "pypsa_app.step_status": "done",
    "pypsa_app.graph_hash": "h",
    "pypsa_app.fact.specs_ready": False,
    "pypsa_app.fact.count": 2,
    "pypsa_app.fact.names": '["a","b"]',
    "pypsa_app.blocking": True,
    "pypsa_app.outcome": "fixed",
}
_PAYLOAD = {
    "pypsa_app.received": f'{{"goal":"{ERROR_MARK}"}}',
    "pypsa_app.received_note": "note in",
    "pypsa_app.report": '{"summary":"x"}',
    "pypsa_app.report_note": "note out",
    "pypsa_app.values": "{}",
}


@pytest.mark.parametrize(
    ("level", "expected"),
    [("metadata", _SKELETON), ("content", _SKELETON | _PAYLOAD)],
)
def test_node_spans_carry_the_walk_and_payload_only_at_content(
    level: telemetry.Level, expected: dict
) -> None:
    exporter = tracing(level)

    with telemetry.node_span(_walk()):
        pass
    telemetry.emit_node(_walk())

    named = {
        "pypsa_app.session_id": "s",
        "pypsa_app.role": "node:diagnosis",
    }
    spans = finished(exporter)
    assert [s.name for s in spans] == ["node:diagnosis", "node:diagnosis"]
    assert [dict(s.attributes) for s in spans] == [expected | named] * 2


def test_set_walk_adds_what_is_known_later_and_none_sets_nothing() -> None:
    exporter = tracing()
    open_walk = _walk(entered_from=None, blocking=None, outcome=None, facts={})

    with telemetry.node_span(open_walk) as span:
        assert "pypsa_app.outcome" not in span.attributes
        telemetry.set_walk(span, _walk(status="failed"))

    attrs = finished(exporter)[0].attributes
    assert attrs["pypsa_app.step_status"] == "failed"
    assert attrs["pypsa_app.outcome"] == "fixed"


async def test_the_turn_span_carries_its_walk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exporter = tracing()

    with telemetry.turn_span(
        "s",
        "m",
        uuid.uuid4(),
        uuid.uuid4(),
        prompt_kind="user",
        answers=[],
        own_words="",
        walk=_walk(),
    ):
        pass

    attrs = finished(exporter)[0].attributes
    assert attrs[telemetry.ATTR_ROLE] == "chat"
    assert {k: attrs[k] for k in _SKELETON} == _SKELETON


def test_enabled_says_whether_a_provider_exists() -> None:
    assert not telemetry.enabled()
    telemetry.reset()
    telemetry.configure(exporter=InMemorySpanExporter(), level="metadata")
    assert telemetry.enabled()


def test_enabled_is_false_when_the_provider_cannot_be_built(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    install_overrides(infra={"telemetry_level": "metadata", "telemetry_salt": "s"})
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector.invalid")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TIMEOUT", "soon")

    assert not telemetry.enabled()
    assert any(r.levelno == logging.WARNING and r.exc_info for r in caplog.records)
