"""`build_conversation` on the generated session span fixtures."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from console.api.conversation import (
    MalformedSpanError,
    _ask_card,
    build_conversation,
)
from console.api.conversation_schemas import (
    AskCard,
    AssistantText,
    ChartCard,
    Conversation,
    Event,
    ReportRef,
    RunRef,
    ToolCall,
    ToolGroup,
    TurnFailure,
    UserText,
)
from tests.helpers.span_fixtures import load_fixture


@pytest.fixture(scope="module")
def content() -> Conversation:
    return build_conversation("s", load_fixture("content"))


@pytest.fixture(scope="module")
def metadata() -> Conversation:
    return build_conversation("s", load_fixture("metadata"))


def _of(turn, cls):
    return [i for i in turn.items if isinstance(i, cls)]


def test_text_in_order_and_markdown_preserved(content: Conversation) -> None:
    assert content.level == "content"
    assert len(content.turns) == 8
    first = content.turns[0]
    assert [type(i) for i in first.items] == [UserText, AssistantText, AskCard]
    assert first.items[0].text == "Set up a Germany 2030 study."
    assert "**Germany**" in _of(content.turns[1], AssistantText)[0].text


def test_ask_card_answers(content: Conversation) -> None:
    card = _of(content.turns[0], AskCard)[0]
    scope, resolution = card.questions
    assert scope.answer.values == ["de"]
    assert scope.default == "de"
    assert scope.options[1].detail == "Slower to solve"
    assert resolution.answer.values == ["1h"]
    assert resolution.answer.other_text == "every 2 hours"
    answered = content.turns[1]
    assert [i.text for i in _of(answered, UserText)] == ["Use the 2013 weather year."]


def test_ask_card_shows_a_number_questions_presets() -> None:
    question = {
        "kind": "number",
        "id": "q1",
        "key": "year",
        "question": "Which year?",
        "unit": "a",
        "presets": [
            {"value": 2030.0, "tag": "near"},
            {"value": 2045.5, "default": True},
        ],
    }

    card = _ask_card("c", {"questions": [question]}, None, None)

    assert card is not None
    (view,) = card.questions
    assert [(o.value, o.label, o.detail) for o in view.options] == [
        ("2030", "2030 a", "near"),
        ("2045.5", "2045.5 a", None),
    ]
    assert view.default == "2045.5"


def test_ask_card_skipped_by_a_typed_reply_is_unanswered() -> None:
    spans = load_fixture("content")
    reply = [s for s in spans if s.name == "turn"][1]
    reply.attributes["pypsa_app.prompt_kind"] = "user"
    del reply.attributes["pypsa_app.answers"]

    card = _of(build_conversation("s", spans).turns[0], AskCard)[0]

    assert all(q.answer is not None and q.answer.unanswered for q in card.questions)


def test_ask_card_of_the_latest_turn_waits_unmarked() -> None:
    spans = load_fixture("content")
    first = next(s for s in spans if s.name == "turn")
    latest = [s for s in spans if s.trace_id == first.trace_id]

    card = _of(build_conversation("s", latest).turns[0], AskCard)[0]

    assert all(q.answer is None for q in card.questions)


def test_ask_card_without_a_prompt_kind_stays_unmarked() -> None:
    # Metadata level and older app builds carry neither answers nor a prompt kind.
    spans = load_fixture("content")
    reply = [s for s in spans if s.name == "turn"][1]
    del reply.attributes["pypsa_app.prompt_kind"]
    del reply.attributes["pypsa_app.answers"]

    card = _of(build_conversation("s", spans).turns[0], AskCard)[0]

    assert all(q.answer is None for q in card.questions)


def test_own_words_come_from_the_turn_span_not_the_prompt_prose() -> None:
    spans = load_fixture("content")
    for span in spans:
        for key in ("gen_ai.input.messages", "pydantic_ai.all_messages"):
            value = span.attributes.get(key)
            if isinstance(value, str):
                span.attributes[key] = value.replace(
                    "In the user's own words:", "The user added:"
                )
    answered = build_conversation("s", spans).turns[1]
    assert [i.text for i in _of(answered, UserText)] == ["Use the 2013 weather year."]


def test_event_turn(content: Conversation) -> None:
    turn = content.turns[3]
    assert turn.prompt_kind == "event"
    assert len(_of(turn, Event)) == 1
    assert not _of(turn, UserText)


def test_cards_follow_their_calls(content: Conversation) -> None:
    items = content.turns[4].items
    kinds = [type(i) for i in items]
    assert kinds.index(ChartCard) == kinds.index(ToolCall) + 1
    chart = _of(content.turns[4], ChartCard)[0]
    assert chart.form == "bar"
    assert chart.columns == ["carrier", "value"]
    assert len(chart.rows) == 10
    assert chart.total == 12
    assert not _of(content.turns[4], ReportRef)
    assert _of(content.turns[6], RunRef)[0].run_id.startswith("7a11")


def test_a_run_config_call_references_its_run() -> None:
    # The fixture's submission, renamed, since both results name the run.
    spans = [
        replace(
            row,
            attributes={
                k: v.replace('"submit_bundle"', '"run_config"')
                if isinstance(v, str)
                else v
                for k, v in row.attributes.items()
            },
        )
        for row in load_fixture("content")
    ]
    turn = build_conversation("s", spans).turns[6]

    assert "run_config" in [c.name for c in _of(turn, ToolCall)]
    assert _of(turn, RunRef)[0].run_id.startswith("7a11")


def test_an_adjusted_chart_shows_the_card_of_a_drawn_one(
    content: Conversation,
) -> None:
    # The fixture's chart calls, renamed, since both tools answer in the same shape.
    spans = [
        replace(
            row,
            attributes={
                k: v.replace('"create_chart"', '"adjust_chart"')
                if isinstance(v, str)
                else v
                for k, v in row.attributes.items()
            },
        )
        for row in load_fixture("content")
    ]
    turn = build_conversation("s", spans).turns[4]
    assert "adjust_chart" in [c.name for c in _of(turn, ToolCall)]
    assert _of(turn, ChartCard) == _of(content.turns[4], ChartCard) != []


def test_report_tools_give_report_refs() -> None:
    turn = build_conversation("s", load_fixture("report")).turns[0]
    refs = _of(turn, ReportRef)
    assert [r.report_id for r in refs] == ["c0de0000-0000-4000-8000-000000000001"] * 2
    assert refs[0].name == "Capacity"


def test_subagent_nested_under_delegate(content: Conversation) -> None:
    turn = next(
        t
        for t in content.turns
        if any(isinstance(i, ToolCall) and i.name == "delegate" for i in t.items)
    )
    delegate = _of(turn, ToolCall)[0]
    assert [c.text for c in delegate.children] == [
        "Check the capacities.",
        "Capacity looks plausible; **no** red flags.",
    ]
    top_text = [i.text for i in _of(turn, AssistantText)]
    assert "Capacity looks plausible; **no** red flags." not in top_text


def test_settle_spec_group(content: Conversation) -> None:
    group = _of(content.turns[2], ToolGroup)[0]
    assert (group.name, group.count, group.errors) == ("settle_spec", 5, 1)
    assert content.turns[2].tool_calls == 5
    assert content.turns[2].tool_errors == 1


def test_retry_marked(content: Conversation) -> None:
    calls = [c for c in _of(content.turns[6], ToolCall) if c.name == "write_bundle"]
    assert [c.retry for c in calls] == [True, False]
    assert calls[0].error
    assert content.turns[6].tool_errors == 1


def test_budget_failure(content: Conversation) -> None:
    turn = content.turns[-1]
    failure = _of(turn, TurnFailure)[0]
    assert failure.kind == "budget"
    assert turn.failed
    assert not any(t.failed for t in content.turns[:-1])


def test_budget_failure_reads_the_failure_kind_not_the_message() -> None:
    spans = load_fixture("content")
    turn = [s for s in spans if s.name == "turn"][-1]
    del turn.attributes["pypsa_app.failure_kind"]

    failure = _of(build_conversation("s", spans).turns[-1], TurnFailure)[0]

    assert "UsageLimitExceeded" in (turn.status_message or "")
    assert failure.kind == "error"


def test_turn_numbers(content: Conversation) -> None:
    turn = content.turns[4]
    assert turn.tool_calls == 1
    assert turn.model_calls == 2
    assert turn.duration_ms >= 0
    assert turn.model == "scripted"


def test_metadata_level(content: Conversation, metadata: Conversation) -> None:
    assert metadata.level == "metadata"
    assert len(metadata.turns) == len(content.turns)
    dump = metadata.model_dump_json()
    assert "Germany" not in dump
    for turn in metadata.turns:
        for item in turn.items:
            assert not isinstance(item, AskCard | ChartCard | ReportRef | RunRef)
            if isinstance(item, UserText | AssistantText):
                assert item.text is None
    assert [t.failed for t in metadata.turns] == [t.failed for t in content.turns]
    assert metadata.turns[-1].failed
    for a, b in zip(content.turns, metadata.turns, strict=True):
        assert (a.tool_calls, a.model_calls) == (b.tool_calls, b.model_calls)
        assert a.tool_errors - b.tool_errors in (0, 1)


def test_malformed_answers_fail_loudly() -> None:
    spans = load_fixture("content")
    turns = [s for s in spans if s.name == "turn"]
    turns[1].attributes["pypsa_app.answers"] = "not json"
    with pytest.raises(MalformedSpanError, match=r"pypsa_app\.answers"):
        build_conversation("s", spans)


def test_non_json_messages_fail_as_a_malformed_span() -> None:
    spans = load_fixture("content")
    chat = next(s for s in spans if s.name.startswith("chat"))
    chat.attributes["gen_ai.output.messages"] = "not json"
    with pytest.raises(MalformedSpanError, match=chat.span_id):
        build_conversation("s", spans)


@pytest.mark.parametrize("parts", [["x"], "abc"])
def test_malformed_message_parts_fail_as_a_malformed_span(parts: object) -> None:
    spans = load_fixture("content")
    chat = next(s for s in spans if s.name.startswith("chat"))
    chat.attributes["gen_ai.output.messages"] = json.dumps([{"parts": parts}])
    with pytest.raises(MalformedSpanError, match=chat.span_id):
        build_conversation("s", spans)


def test_replayed_prompt_of_a_failed_turn_is_not_read_again() -> None:
    # The history replays a failed turn's prompt as user text ahead of the new one.
    spans = load_fixture("content")
    turn = [s for s in spans if s.name == "turn"][4]
    chat = next(
        s for s in spans if s.trace_id == turn.trace_id and s.name.startswith("chat")
    )
    messages = json.loads(chat.attributes["gen_ai.input.messages"])
    prompt = messages[-1]
    replayed = {"role": "user", "parts": [{"type": "text", "content": "Replayed."}]}
    messages.insert(len(messages) - 1, replayed)
    prompt["parts"].insert(0, {"type": "text", "content": "Also replayed."})
    chat.attributes["gen_ai.input.messages"] = json.dumps(messages)
    before = build_conversation("s", load_fixture("content")).turns[4]
    after = build_conversation("s", spans).turns[4]
    assert [i.text for i in _of(after, UserText)] == [
        i.text for i in _of(before, UserText)
    ]


def test_content_session_without_prompt_kind_keeps_its_text() -> None:
    # App builds older than the prompt kind attribute still record content.
    spans = load_fixture("content")
    for span in spans:
        span.attributes.pop("pypsa_app.prompt_kind", None)

    conversation = build_conversation("s", spans)

    assert conversation.level == "content"
    assert conversation.turns[0].items[0].text == "Set up a Germany 2030 study."


def test_subagent_budget_stop_it_salvaged_leaves_the_turn_unfailed() -> None:
    # spawn.py catches a subagent's own request limit and the main turn finishes.
    spans = load_fixture("content")
    index, sub = next(
        (i, s) for i, s in enumerate(spans) if s.name == "invoke_agent analyst"
    )
    spans[index] = replace(
        sub,
        status_code=2,
        status_message="UsageLimitExceeded: the next request exceeds the limit",
    )

    turn = next(
        t for t in build_conversation("s", spans).turns if t.trace_id == sub.trace_id
    )

    assert not turn.failed
    assert not [i for i in turn.items if isinstance(i, TurnFailure)]
