"""In-process tests for the scripted fake model server, no stack.

Covers the pure directive/reply/body functions directly and the HTTP surface
against a real server on an ephemeral port, mirroring the interfaces the
integration suite drives black-box once wired in as the `fakellm` compose
service.
"""

from __future__ import annotations

import json
import threading
import time
from http.server import ThreadingHTTPServer
from typing import TYPE_CHECKING

import httpx
import pytest
from pydantic import TypeAdapter

from pypsa_app.backend.schemas.questions import QuestionDraft
from pypsa_app.backend.services.study.asks import place_batch
from tests.support.fakes.fakellm import (
    MODEL_ID,
    Reply,
    _Handler,
    completion_chunks,
    open_gate,
    parse_directive,
    release_gate,
    reply_for,
)
from tests.support.waiting import wait_for

if TYPE_CHECKING:
    from collections.abc import Iterator


def test_parse_directive_shell() -> None:
    call = parse_directive("!shell id -u")
    assert call is not None
    assert call.name == "run_shell"
    assert call.arguments == {"command": "id -u"}


def test_parse_directive_python_multiline() -> None:
    call = parse_directive("!python\nprint('a')\nprint('b')")
    assert call is not None
    assert call.name == "run_python"
    assert call.arguments == {"script": "print('a')\nprint('b')"}


def test_parse_directive_dryrun() -> None:
    call = parse_directive("!dryrun config/config.yaml --forceall")
    assert call is not None
    assert call.name == "dry_run"
    assert call.arguments == {
        "configfile": "config/config.yaml",
        "extra_args": ["--forceall"],
    }


def test_parse_directive_run_with_a_backend() -> None:
    call = parse_directive("!run config/config.yaml slurm")
    assert call is not None
    assert call.name == "run_config"
    assert call.arguments == {"configfile": "config/config.yaml", "backend": "slurm"}


def test_parse_directive_run_without_a_backend_leaves_it_out() -> None:
    call = parse_directive("!run config/config.yaml")
    assert call is not None
    assert call.name == "run_config"
    assert call.arguments == {"configfile": "config/config.yaml"}


def test_parse_directive_workflow() -> None:
    call = parse_directive("!workflow http://gitserver/missing.git")
    assert call is not None
    assert call.name == "clone_workflow"
    assert call.arguments == {"url": "http://gitserver/missing.git"}


def test_parse_directive_next_calls_the_target_tool() -> None:
    call = parse_directive("!next study_scope")
    assert call is not None
    assert call.name == "study_scope"
    assert call.arguments == {}


def test_parse_directive_next_takes_the_handover_as_json() -> None:
    call = parse_directive('!next study_scope\n{"topic": "heat-pumps"}')
    assert call is not None
    assert call.name == "study_scope"
    assert call.arguments == {"topic": "heat-pumps"}


def test_parse_directive_next_ignores_a_hold_line() -> None:
    call = parse_directive("!next study_scope\n!hold 7")
    assert call is not None
    assert call.arguments == {}


def test_parse_directive_settle_maps_the_json_entry() -> None:
    call = parse_directive(
        "!settle model\n"
        '{"value": "workflow", "why": "the project\'s workflow has no profile"}'
    )
    assert call is not None
    assert call.name == "settle_spec"
    assert call.arguments == {
        "key": "model",
        "value": "workflow",
        "why": "the project's workflow has no profile",
    }


def test_parse_directive_settle_keeps_a_null_value() -> None:
    call = parse_directive('!settle policy\n{"value": null, "why": "none in scope"}')
    assert call is not None
    assert call.arguments == {"key": "policy", "value": None, "why": "none in scope"}


def test_parse_directive_drop() -> None:
    call = parse_directive("!drop notes")
    assert call is not None
    assert call.name == "drop_spec"
    assert call.arguments == {"key": "notes"}


def test_parse_directive_bundle_wraps_the_parsed_json() -> None:
    call = parse_directive(
        '!bundle\n{"model": "workflow", "changes": [{"key": "fail", "value": false}]}'
    )
    assert call is not None
    assert call.name == "write_bundle"
    assert call.arguments == {
        "bundle": {"model": "workflow", "changes": [{"key": "fail", "value": False}]}
    }


def test_parse_directive_ask_carries_the_json_questions() -> None:
    questions = [{"kind": "text", "key": "notes", "question": "Anything else?"}]
    call = parse_directive("!ask\n" + json.dumps(questions))
    assert call is not None
    assert call.name == "ask"
    assert call.arguments == {"questions": questions}


def test_parse_directive_bare_ask_is_a_batch_place_batch_accepts() -> None:
    call = parse_directive("!ask")
    assert call is not None
    assert call.name == "ask"
    drafts = TypeAdapter(list[QuestionDraft]).validate_python(
        call.arguments["questions"]
    )
    batch = place_batch(drafts, None)
    assert [q.kind for q in batch.questions] == ["choice", "number", "text"]


def test_parse_directive_check() -> None:
    call = parse_directive("!check")
    assert call is not None
    assert call.name == "check_study"
    assert call.arguments == {}


def test_parse_directive_close() -> None:
    call = parse_directive("!close 8a3a2e6e-0000-0000-0000-000000000000")
    assert call is not None
    assert call.name == "close_study"
    assert call.arguments == {"run_id": "8a3a2e6e-0000-0000-0000-000000000000"}


def test_parse_directive_artifact_is_gone() -> None:
    assert parse_directive("!artifact specs.yaml\nkeys: {}\n") is None


def test_parse_directive_submit() -> None:
    call = parse_directive("!submit")
    assert call is not None
    assert call.name == "submit_bundle"
    assert call.arguments == {}


def test_parse_directive_review_calls_the_bundle_review_tool() -> None:
    call = parse_directive("!review")
    assert call is not None
    assert call.name == "bundle_review"
    assert call.arguments == {"note": "review"}


def _tool(name: str) -> dict:
    return {"type": "function", "function": {"name": name, "parameters": {}}}


def test_reply_for_has_the_reviewer_child_read_the_bundle_then_report() -> None:
    tools = [_tool("read_bundle"), _tool("final_result")]
    first = reply_for([{"role": "user", "content": "Note: x"}], tools)
    assert first.tool_call is not None
    assert first.tool_call.name == "read_bundle"
    reply = reply_for(
        [{"role": "user", "content": "Note: x"}, {"role": "tool", "content": "{}"}],
        tools,
    )
    assert reply.tool_call is not None
    assert reply.tool_call.name == "final_result"
    assert reply.tool_call.arguments["outcome"] == "reviewed"
    assert reply.tool_call.arguments["dry_run_ok"] is True
    assert reply.tool_call.arguments["findings"] == []
    assert reply.tool_call.arguments["plain_summary"]


def test_reply_for_ignores_requests_without_output_tools() -> None:
    reply = reply_for([{"role": "user", "content": "hi"}], [_tool("read_file")])
    assert reply.text == "ok"
    assert reply.tool_call is None


def test_parse_directive_none_for_plain_text() -> None:
    assert parse_directive("just a normal message") is None


def test_reply_for_echoes_trailing_tool_message() -> None:
    messages = [
        {"role": "user", "content": "!shell id -u"},
        {"role": "assistant", "content": None},
        {"role": "tool", "content": '{"stdout": "0\\n", "exit_code": 0}'},
    ]
    reply = reply_for(messages)
    assert reply.tool_call is None
    assert reply.text == '{"stdout": "0\\n", "exit_code": 0}'
    # It really is the tool message's content verbatim.
    assert json.loads(reply.text) == {"stdout": "0\n", "exit_code": 0}


def test_reply_for_answers_ok_for_directive_free_prompt() -> None:
    messages = [{"role": "user", "content": "hello there"}]
    reply = reply_for(messages)
    assert reply.text == "ok"
    assert reply.tool_call is None


def test_reply_for_returns_tool_call_for_directive() -> None:
    messages = [{"role": "user", "content": "!shell echo hi"}]
    reply = reply_for(messages)
    assert reply.text is None
    assert reply.tool_call is not None
    assert reply.tool_call.name == "run_shell"
    assert reply.tool_call.arguments == {"command": "echo hi"}


@pytest.fixture
def server_url() -> Iterator[str]:
    """A real fakellm server on an ephemeral port, torn down after the test."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join()


def test_get_v1_models_lists_the_fake_model(server_url: str) -> None:
    response = httpx.get(f"{server_url}/v1/models")
    assert response.status_code == 200
    ids = [entry["id"] for entry in response.json()["data"]]
    assert MODEL_ID in ids


def test_non_streaming_completion_carries_one_tool_call(server_url: str) -> None:
    response = httpx.post(
        f"{server_url}/v1/chat/completions",
        json={
            "model": MODEL_ID,
            "messages": [{"role": "user", "content": "!shell echo hi"}],
            "stream": False,
        },
    )
    assert response.status_code == 200
    body = response.json()
    message = body["choices"][0]["message"]
    assert body["choices"][0]["finish_reason"] == "tool_calls"
    tool_calls = message["tool_calls"]
    assert len(tool_calls) == 1
    arguments = json.loads(tool_calls[0]["function"]["arguments"])
    assert arguments == {"command": "echo hi"}


def test_streaming_completion_reassembles_to_the_same_call(server_url: str) -> None:
    with httpx.stream(
        "POST",
        f"{server_url}/v1/chat/completions",
        json={
            "model": MODEL_ID,
            "messages": [{"role": "user", "content": "!shell echo hi"}],
            "stream": True,
        },
    ) as response:
        assert response.status_code == 200
        lines = [line for line in response.iter_lines() if line.strip()]

    assert lines[-1] == "data: [DONE]"

    arguments_json = ""
    function_name = None
    finish_reasons = []
    for line in lines[:-1]:
        payload = json.loads(line.removeprefix("data: "))
        delta = payload["choices"][0]["delta"]
        finish_reasons.append(payload["choices"][0]["finish_reason"])
        for call in delta.get("tool_calls", []):
            if call["function"].get("name"):
                function_name = call["function"]["name"]
            arguments_json += call["function"].get("arguments", "")

    assert function_name == "run_shell"
    assert json.loads(arguments_json) == {"command": "echo hi"}
    assert finish_reasons[-1] == "tool_calls"


def test_reply_for_a_hold_directive_is_a_paused_text_reply() -> None:
    reply = reply_for([{"role": "user", "content": "!hold 0.1"}])

    assert reply.tool_call is None
    assert reply.hold == 0.1
    assert reply.text == "held"


def test_a_hold_line_after_a_directive_pauses_the_final_answer() -> None:
    messages = [
        {"role": "user", "content": "!next study_scope\n!hold 7"},
        {"role": "tool", "content": "loaded"},
    ]

    reply = reply_for(messages)

    assert (reply.text, reply.hold) == ("loaded", 7.0)
    assert (
        reply_for([{"role": "user", "content": "!next study_scope"}, messages[1]]).hold
        is None
    )


def test_a_streamed_hold_sends_the_first_chunk_before_the_pause(
    server_url: str,
) -> None:
    arrivals: list[tuple[float, str]] = []
    with httpx.stream(
        "POST",
        f"{server_url}/v1/chat/completions",
        json={
            "model": MODEL_ID,
            "messages": [{"role": "user", "content": "!hold 0.4"}],
            "stream": True,
        },
    ) as response:
        for line in response.iter_lines():
            if not line.startswith("data: {"):
                continue
            delta = json.loads(line.removeprefix("data: "))["choices"][0]["delta"]
            if delta.get("content"):
                arrivals.append((time.monotonic(), delta["content"]))

    assert "".join(text for _, text in arrivals) == "held"
    assert len(arrivals) == 2
    assert arrivals[1][0] - arrivals[0][0] >= 0.35


class _Drain:
    """Stream a reply's content deltas and a `stop` marker into a list on a thread."""

    def __init__(self, reply: Reply) -> None:
        self.received: list[str] = []
        self._thread = threading.Thread(target=self._run, args=(reply,), daemon=True)
        self._thread.start()

    def _run(self, reply: Reply) -> None:
        for line in completion_chunks(reply, MODEL_ID):
            if not line.startswith("data: {"):
                continue
            choice = json.loads(line.removeprefix("data: "))["choices"][0]
            if choice["delta"].get("content"):
                self.received.append(choice["delta"]["content"])
            if choice["finish_reason"] == "stop":
                self.received.append("stop")

    def wait_for(self, count: int, timeout: float = 5.0) -> None:
        wait_for(
            lambda: len(self.received) >= count or None,
            timeout=timeout,
            interval=0.01,
            message=lambda: repr(self.received),
        )

    def still_held(self, window: float) -> None:
        """Assert the stream stays blocked for ``window`` seconds."""
        self._thread.join(window)
        assert self._thread.is_alive(), self.received

    def join(self, timeout: float = 5.0) -> None:
        self._thread.join(timeout)
        assert not self._thread.is_alive()


def _gated(gate: str) -> Reply:
    return reply_for([{"role": "user", "content": f"!hold gate:{gate}"}])


def test_a_gated_reply_streams_the_first_half_and_then_stops() -> None:
    drain = _Drain(_gated(open_gate()))
    drain.wait_for(1)
    drain.still_held(0.2)
    assert drain.received == ["he"]


def test_a_gated_reply_finishes_only_after_its_release() -> None:
    gate = open_gate()
    drain = _Drain(_gated(gate))
    drain.wait_for(1)
    release_gate(gate)
    drain.join()
    assert drain.received == ["he", "ld", "stop"]


def test_a_gate_released_before_streaming_passes_straight_through() -> None:
    gate = open_gate()
    release_gate(gate)
    started = time.monotonic()
    drain = _Drain(_gated(gate))
    drain.join()
    assert drain.received == ["he", "ld", "stop"]
    assert time.monotonic() - started < 1.0


def test_an_unreleased_gate_gives_up_after_its_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("tests.support.fakes.fakellm.GATE_TIMEOUT", 0.2)
    started = time.monotonic()
    drain = _Drain(_gated(open_gate()))
    drain.join()
    assert drain.received == ["he", "ld", "stop"]
    assert 0.15 <= time.monotonic() - started < 2.0


def test_two_gates_release_independently() -> None:
    first, second = open_gate(), open_gate()
    assert first != second
    one, two = _Drain(_gated(first)), _Drain(_gated(second))
    one.wait_for(1)
    two.wait_for(1)
    release_gate(second)
    two.join()
    assert two.received == ["he", "ld", "stop"]
    assert one.received == ["he"]
    release_gate(first)
    one.join()
    assert one.received == ["he", "ld", "stop"]


def test_reply_for_parses_a_gate_as_first_line_and_after_a_directive() -> None:
    assert (_gated("x").text, _gated("x").gate, _gated("x").hold) == ("held", "x", None)
    messages = [
        {"role": "user", "content": "!next study_scope\n!hold gate:x"},
        {"role": "tool", "content": "loaded"},
    ]
    reply = reply_for(messages)
    assert (reply.text, reply.gate, reply.hold) == ("loaded", "x", None)
    call = parse_directive("!next study_scope\n!hold gate:x")
    assert call is not None
    assert call.arguments == {}
