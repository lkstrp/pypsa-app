"""build_history turns session messages into the agent service's history entries."""

import uuid
from typing import Any

import pytest

from pypsa_app.backend.models import AgentMessage
from pypsa_app.backend.services.assistant.history import build_history

Rows = list[AgentMessage]


@pytest.fixture
def rows() -> Rows:
    """The step's active rows, oldest first, as `MessageThreads.rows` returns them."""
    return []


def add_text_message(
    rows: Rows, role: str, text: str, status: str = "complete"
) -> AgentMessage:
    message = AgentMessage(
        id=uuid.uuid4(),
        role=role,
        parts={"version": 1, "parts": [{"type": "text", "text": text}]},
        status=status,
    )
    rows.append(message)
    return message


def add_recorded_message(
    rows: Rows, model_messages: list[dict[str, Any]], status: str = "complete"
) -> AgentMessage:
    message = add_text_message(rows, "assistant", "ignored", status)
    message.model_messages = model_messages
    return message


def test_skips_user_row_before_recorded_assistant_row(rows: Rows) -> None:
    add_text_message(rows, "user", "hi")
    add_recorded_message(rows, [{"kind": "request", "parts": []}])
    add_text_message(rows, "user", "the new prompt")

    history = build_history(rows)

    assert history == [
        {"kind": "recorded", "messages": [{"kind": "request", "parts": []}]}
    ]


@pytest.mark.parametrize("status", ["error", "streaming"])
def test_an_unfinished_assistant_row_is_dropped_and_the_user_text_before_it_kept(
    rows: Rows, status: str
) -> None:
    add_text_message(rows, "user", "hi")
    add_text_message(rows, "assistant", "partial", status=status)
    add_text_message(rows, "user", "the new prompt")

    history = build_history(rows)

    assert history == [{"kind": "text", "role": "user", "content": "hi"}]


def test_excludes_the_final_prompt_row(rows: Rows) -> None:
    add_text_message(rows, "user", "only prompt")

    history = build_history(rows)

    assert history == []


def test_event_row_becomes_user_text(rows: Rows) -> None:
    add_text_message(rows, "event", "run finished")
    add_text_message(rows, "user", "the new prompt")

    history = build_history(rows)

    assert history == [{"kind": "text", "role": "user", "content": "run finished"}]


def test_complete_assistant_without_model_messages_becomes_text(rows: Rows) -> None:
    add_text_message(rows, "user", "hi")
    add_text_message(rows, "assistant", "hello there")
    add_text_message(rows, "user", "the new prompt")

    history = build_history(rows)

    assert history == [
        {"kind": "text", "role": "user", "content": "hi"},
        {"kind": "text", "role": "assistant", "content": "hello there"},
    ]


def _compacted(
    rows: Rows,
    prompt: AgentMessage,
    summary: str,
    blob: str,
    status: str = "complete",
) -> AgentMessage:
    message = add_recorded_message(rows, [{"blob": blob}], status=status)
    message.prompt_id = prompt.id
    message.compact_summary = summary
    return message


def test_history_after_a_compaction_is_summary_then_its_turn_then_later_turns(
    rows: Rows,
) -> None:
    first = add_text_message(rows, "user", "one")
    add_recorded_message(rows, [{"blob": "one"}]).prompt_id = first.id
    second = add_text_message(rows, "user", "two")
    _compacted(rows, second, "gist", "two")
    add_text_message(rows, "user", "three")
    add_text_message(rows, "assistant", "three-reply")
    add_text_message(rows, "user", "the new prompt")

    assert build_history(rows) == [
        {"kind": "summary", "content": "gist"},
        {"kind": "recorded", "messages": [{"blob": "two"}]},
        {"kind": "text", "role": "user", "content": "three"},
        {"kind": "text", "role": "assistant", "content": "three-reply"},
    ]


def test_a_second_compaction_supersedes_the_first(rows: Rows) -> None:
    first = add_text_message(rows, "user", "one")
    _compacted(rows, first, "old gist", "one")
    second = add_text_message(rows, "user", "two")
    _compacted(rows, second, "new gist", "two")
    add_text_message(rows, "user", "the new prompt")

    assert build_history(rows) == [
        {"kind": "summary", "content": "new gist"},
        {"kind": "recorded", "messages": [{"blob": "two"}]},
    ]


def test_an_errored_compacting_row_is_ignored(rows: Rows) -> None:
    prompt = add_text_message(rows, "user", "one")
    _compacted(rows, prompt, "gist", "one", status="error")
    add_text_message(rows, "user", "the new prompt")

    assert build_history(rows) == [{"kind": "text", "role": "user", "content": "one"}]


def test_a_compacting_turn_whose_prompt_is_the_final_prompt_is_ignored(
    rows: Rows,
) -> None:
    prompt = add_text_message(rows, "user", "one")
    add_recorded_message(rows, [{"blob": "one"}]).prompt_id = prompt.id
    final = add_text_message(rows, "user", "regenerated prompt")
    _compacted(rows, final, "gist", "regen")

    history = build_history(rows)

    assert history[0] == {"kind": "recorded", "messages": [{"blob": "one"}]}
    assert all(entry["kind"] != "summary" for entry in history)
