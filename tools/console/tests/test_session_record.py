"""`derive_record` and `resolve_outcome` on the span fixtures."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from console.api.conversation import build_conversation
from console.api.conversation_schemas import ToolCall
from console.api.session_record import (
    EvalVerdict,
    SessionRecord,
    _stage,
    derive_record,
    resolve_outcome,
)
from console.evals.outcome import ExpectationResult
from console.store.schedules import ModelPrice
from tests.helpers.span_fixtures import load_fixture

if TYPE_CHECKING:
    from console.evals.pricing import PriceTable
    from console.store.spans import SpanRecord

_PRICES: PriceTable = {
    "scripted": ModelPrice(input=1.0, output=2.0, cache_read=0.1, cache_write=1.0)
}


def _record(
    spans: list[SpanRecord],
    prices: PriceTable | None = None,
    verdict: EvalVerdict | None = None,
) -> SessionRecord:
    return derive_record(
        "s",
        spans,
        build_conversation("s", spans),
        _PRICES if prices is None else prices,
        verdict,
    )


def _with_user_texts(texts: list[str], first_turn: int = 4) -> list[SpanRecord]:
    """The content fixture with each turn's new user text replaced in order."""
    spans = copy.deepcopy(load_fixture("content"))
    turns = [s for s in spans if s.name == "turn"]
    # Turns 4 and 5 both open with a plain user prompt.
    for turn, text in zip(turns[first_turn:], texts, strict=False):
        first = next(
            c
            for c in spans
            if c.trace_id == turn.trace_id and c.name.startswith("chat")
        )
        messages = json.loads(first.attributes["gen_ai.input.messages"])
        last = next(m for m in reversed(messages) if m["role"] == "user")
        part = next(p for p in last["parts"] if p["type"] == "text")
        part["content"] = text
        first.attributes["gen_ai.input.messages"] = json.dumps(messages)
    return spans


@pytest.fixture(scope="module")
def content() -> SessionRecord:
    return _record(load_fixture("content"))


def test_content_session_record(content: SessionRecord) -> None:
    spans = load_fixture("content")
    conversation = build_conversation("s", spans)
    assert content.level == "content"
    assert content.stage == "run"
    assert content.source == "dev"
    assert content.turns == len(conversation.turns)
    assert content.model_calls == sum(t.model_calls for t in conversation.turns)
    assert content.tool_calls == sum(t.tool_calls for t in conversation.turns)
    assert content.tool_errors == 2
    assert content.answers
    assert any(s.kind == "tool_error" and s.count == 2 for s in content.signals)
    assert content.ending == "run"
    assert not content.reports
    assert content.runs
    assert content.model == "scripted"
    assert content.cost_eur is not None
    assert content.input_tokens > 0
    assert content.tile is None


def test_report_session_ends_on_its_report() -> None:
    record = _record(load_fixture("report"))
    assert record.ending == "report"
    assert record.reports == ["c0de0000-0000-4000-8000-000000000001"]
    assert any(s.kind == "report" and s.count == 1 for s in record.signals)


def test_unpriced_model_gives_no_cost() -> None:
    assert _record(load_fixture("content"), prices={}).cost_eur is None


def test_regenerate_counted() -> None:
    texts = [
        "Set up a Germany 2030 study.",
        "Set up a Germany 2030 study.",
    ]
    record = _record(_with_user_texts(texts))
    assert record.regenerates == 1
    assert any(s.kind == "regenerate" for s in record.signals)


def test_rephrase_counted() -> None:
    texts = ["Set up a Germany 2030 study.", "Set up a Germany 2035 study."]
    record = _record(_with_user_texts(texts))
    assert any(s.kind == "rephrase" and s.count == 1 for s in record.signals)
    assert record.regenerates == 0


def test_outcome_abandoned_past_idle_and_active_before(content: SessionRecord) -> None:
    open_record = content.model_copy(update={"ending": None, "stage": "bundle"})
    idle = timedelta(hours=24)
    late = open_record.last_activity + timedelta(hours=25)
    early = open_record.last_activity + timedelta(hours=1)
    abandoned = resolve_outcome(open_record, late, idle)
    assert abandoned.label == "abandoned at bundle"
    assert abandoned.kind == "abandoned"
    assert resolve_outcome(open_record, early, idle).kind == "active"
    finished = resolve_outcome(content, late, idle)
    assert finished.label == "finished with a run"
    assert finished.kind == "finished"


def test_eval_record_shows_its_verdict() -> None:
    verdict = EvalVerdict(
        batch="b1",
        interview="i1",
        case="case",
        passed=False,
        expectations=[
            ExpectationResult(
                name="stage", expected="results", observed="run", result="fail"
            )
        ],
    )
    record = _record(load_fixture("content"), verdict=verdict)
    outcome = resolve_outcome(record, datetime.now(UTC), timedelta(hours=1))
    assert record.source == "eval"
    assert record.eval is not None
    assert record.eval.expectations[0].name == "stage"
    assert outcome.label == "failed"
    assert outcome.kind == "eval"
    assert outcome.kind != "finished"


def test_subagent_output_tool_is_no_cancel(content: SessionRecord) -> None:
    # A subagent's structured report ends on `final_result`, which gets no
    # `execute_tool` span.
    spans = copy.deepcopy(load_fixture("content"))
    analyst = next(s for s in spans if s.span_id == "000000000000001f")
    analyst.attributes["gen_ai.output.messages"] = json.dumps(
        [
            {
                "role": "assistant",
                "parts": [
                    {
                        "type": "tool_call",
                        "id": "call_final",
                        "name": "final_result",
                        "arguments": {"summary": "ok"},
                    }
                ],
            }
        ]
    )
    cancels = [s.count for s in content.signals if s.kind == "cancel"]
    assert [s.count for s in _record(spans).signals if s.kind == "cancel"] == cancels


def test_unexecuted_main_agent_call_is_a_cancel() -> None:
    # Drop the `execute_tool` span of the main agent's `create_chart` call.
    spans = [s for s in load_fixture("content") if s.span_id != "0000000000000017"]
    record = _record(spans)
    assert any(s.kind == "cancel" and s.count == 1 for s in record.signals)


def test_tile_read_from_the_received_block() -> None:
    # A tile pick reaches the model only as the step's received JSON.
    spans = copy.deepcopy(load_fixture("content"))
    first = next(s for s in spans if s.name.startswith("chat"))
    received = json.dumps({"topic": "capacity-expansion"}, indent=2)
    text = (
        "You are the assistant.\n\n"
        f"You were handed this when the step opened:\n\n{received}"
    )
    first.attributes["gen_ai.system_instructions"] = json.dumps(
        [{"type": "text", "content": text}]
    )

    assert _record(spans).tile == "capacity-expansion"


@pytest.mark.parametrize(
    ("kind", "stage"), [("report", "results"), ("map", "run")], ids=["report", "map"]
)
def test_only_a_saved_report_moves_the_stage_to_results(kind: str, stage: str) -> None:
    def call(name: str, result: object = None) -> ToolCall:
        return ToolCall(call_id=name, span_id=None, name=name, result=result)

    items = [call("submit_bundle"), call("save_document", {"kind": kind})]
    conversation = SimpleNamespace(turns=[SimpleNamespace(items=items)])

    assert _stage(conversation) == stage  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("name", "stage"),
    [
        ("create_report", "results"),
        ("edit_report", "results"),
        ("save_document", "run"),
    ],
)
def test_a_report_tool_moves_the_stage_without_a_recorded_result(
    name: str, stage: str
) -> None:
    items = [
        ToolCall(call_id=n, span_id=None, name=n, result=None)
        for n in ("submit_bundle", name)
    ]
    conversation = SimpleNamespace(turns=[SimpleNamespace(items=items)])

    assert _stage(conversation) == stage  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("names", "stage"),
    [
        (["study_change", "run_config"], "run"),
        (["study_change", "run_config", "study_results", "create_report"], "results"),
        (["run_config"], "scoping"),
        (["study_change", "chat", "run_config"], "scoping"),
    ],
    ids=["run", "results", "no-study", "left"],
)
def test_a_run_from_the_change_stage_moves_the_stage(
    names: list[str], stage: str
) -> None:
    items = [ToolCall(call_id=n, span_id=None, name=n, result=None) for n in names]
    conversation = SimpleNamespace(turns=[SimpleNamespace(items=items)])

    assert _stage(conversation) == stage  # type: ignore[arg-type]


def test_a_refused_run_leaves_the_stage() -> None:
    items = [
        ToolCall(call_id="a", span_id=None, name="study_change", result=None),
        ToolCall(call_id="b", span_id=None, name="run_config", failed=True),
    ]
    conversation = SimpleNamespace(turns=[SimpleNamespace(items=items)])

    assert _stage(conversation) == "scoping"  # type: ignore[arg-type]
