"""Scripted OpenAI-compatible fake model server, standard library only.

Drives the assistant black-box over HTTP in the integration suite. It scripts the
agent's tools, picked from a directive in the last user message. `!hold <seconds>`
streams one text chunk, sleeps, then streams the rest, so a turn can be cancelled
mid-stream. A request that offers the review output tool (the reviewer child)
first reads the bundle, then answers with that output tool, a clean review. A tool
result always ends a turn in plain text, so exactly one tool call
happens per turn. A `!hold <seconds>` line after the directive pauses that final
answer, so a turn can be held past a tool call.

`!hold gate:<name>` pauses at the same point until `release_gate(name)` or
`GATE_TIMEOUT`, so a test can assert a mid-turn state without racing a sleep. Name
the gate with `open_gate()`. The gate lives in this process only: it reaches the
threaded test server but not the compose service.

Runnable standalone (`python tests/support/fakes/fakellm.py [--port N]`), and as
the `fakellm` service in `compose/compose.test.yaml` (run on the
`pypsa-app:dev` image, stdlib only).
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterator

MODEL_ID = "fake-scripted"
DEFAULT_PORT = 8080

# Matches `WAIT` in `tests/support/turn_api.py`; this module stays stdlib-only, so it
# cannot import it. Read at call time, so a test can monkeypatch it.
GATE_TIMEOUT = 10.0

_gates: dict[str, threading.Event] = {}
_gates_lock = threading.Lock()


def _gate(name: str) -> threading.Event:
    with _gates_lock:
        return _gates.setdefault(name, threading.Event())


def open_gate() -> str:
    """A fresh gate name, unique across processes and tests."""
    return uuid.uuid4().hex


def release_gate(name: str) -> None:
    """Let a reply held on `name` continue, or pass through once it gets there."""
    _gate(name).set()


def reset_gates() -> None:
    """Free every reply still held, then forget all gates."""
    with _gates_lock:
        for event in _gates.values():
            event.set()
        _gates.clear()


@dataclass(frozen=True)
class ToolCall:
    name: str
    arguments: dict[str, object]


@dataclass(frozen=True)
class Reply:
    text: str | None
    tool_call: ToolCall | None
    # Seconds a streamed reply waits between its first text chunk and the rest.
    hold: float | None = None
    # Gate name a streamed reply waits on between its first text chunk and the rest.
    gate: str | None = None


# A bare `!ask`: one card of each kind, a batch `asks.place_batch` accepts.
CANNED_ASK: list[dict[str, Any]] = [
    {
        "kind": "choice",
        "key": "foresight",
        "question": "How far ahead should the model plan?",
        "options": [
            {"value": "overnight", "label": "Overnight", "default": True},
            {"value": "myopic", "label": "Myopic"},
        ],
    },
    {
        "kind": "number",
        "key": "emissions_target",
        "question": "What emissions reduction do you target per horizon?",
        "unit": "% vs 1990",
        "fields": [
            {"name": "y2030", "label": "2030", "default": 55},
            {"name": "y2040", "label": "2040", "default": 80},
            {"name": "y2050", "label": "2050", "default": 100},
        ],
    },
    {
        "kind": "text",
        "key": "question",
        "question": "What should the study answer?",
        "readings": [
            "How much does the system cost?",
            "Which technologies does it build?",
        ],
    },
]


def _parse_payload(text: str) -> Any:
    """The directive's following lines as JSON."""
    return json.loads(text)


def parse_directive(text: str) -> ToolCall | None:
    """Parse the scripted directive grammar out of a message's first line.

    `!shell <command>` -> `run_shell`. `!python` (script on the following
    lines) -> `run_python`. `!dryrun <configfile> [<extra arg> ...]` ->
    `dry_run`.
    `!run <configfile> [<backend>]` -> `run_config`, `backend` left out when
    not given. `!next <target>` (the handover as a JSON mapping on the following
    lines, if any) -> the `<target>` Next tool. `!settle <key>` (a mapping of
    `value` and `why` on the following lines) -> `settle_spec`. `!drop <key>`
    -> `drop_spec`. `!bundle` (the bundle on the following lines) ->
    `write_bundle` with `{"bundle": <parsed>}`. `!check` -> `check_study`.
    `!ask` (a JSON list of questions on the following lines) -> `ask`.
    `!submit` -> `submit_bundle`. `!close <run_id>` -> `close_study`. Anything
    else is not a directive.

    The following lines parse as JSON: the compose service runs on a bare
    image with no dependencies, so it has no YAML parser.
    """
    first_line, _, rest = text.partition("\n")
    first_line = first_line.strip()

    if first_line.startswith("!shell "):
        command = first_line.removeprefix("!shell ")
        return ToolCall(name="run_shell", arguments={"command": command})

    if first_line == "!python":
        return ToolCall(name="run_python", arguments={"script": rest})

    if first_line.startswith("!dryrun "):
        configfile, *extra_args = first_line.removeprefix("!dryrun ").split()
        return ToolCall(
            name="dry_run",
            arguments={
                "configfile": configfile,
                "extra_args": extra_args,
            },
        )

    if first_line.startswith("!run "):
        configfile, *backend = first_line.removeprefix("!run ").split(maxsplit=1)
        arguments: dict[str, object] = {"configfile": configfile}
        if backend:
            arguments["backend"] = backend[0]
        return ToolCall(name="run_config", arguments=arguments)

    if first_line.startswith("!next "):
        target = first_line.removeprefix("!next ").strip()
        payload = "\n".join(
            line for line in rest.split("\n") if not line.startswith("!hold")
        )
        handover = _parse_payload(payload) if payload.strip() else {}
        return ToolCall(name=target, arguments=handover)

    if first_line.startswith("!settle "):
        key = first_line.removeprefix("!settle ").strip()
        entry = _parse_payload(rest)
        return ToolCall(
            name="settle_spec",
            arguments={"key": key, "value": entry["value"], "why": entry["why"]},
        )

    if first_line.startswith("!drop "):
        key = first_line.removeprefix("!drop ").strip()
        return ToolCall(name="drop_spec", arguments={"key": key})

    if first_line == "!bundle":
        return ToolCall(name="write_bundle", arguments={"bundle": _parse_payload(rest)})

    if first_line == "!ask":
        questions = _parse_payload(rest) if rest.strip() else CANNED_ASK
        return ToolCall(name="ask", arguments={"questions": questions})

    if first_line == "!check":
        return ToolCall(name="check_study", arguments={})

    if first_line == "!review":
        return ToolCall(name="bundle_review", arguments={"note": "review"})

    if first_line == "!submit":
        return ToolCall(name="submit_bundle", arguments={})

    if first_line.startswith("!close "):
        run_id = first_line.removeprefix("!close ").strip()
        return ToolCall(name="close_study", arguments={"run_id": run_id})

    return None


def _parse_hold_line(line: str) -> tuple[float | None, str | None] | None:
    """`(seconds, gate)` of a `!hold <seconds>` or `!hold gate:<name>` line."""
    line = line.strip()
    if not line.startswith("!hold "):
        return None
    value = line.removeprefix("!hold ").strip()
    if value.startswith("gate:"):
        return None, value.removeprefix("gate:")
    return float(value), None


_REVIEW = {
    "findings": [],
    "outcome": "reviewed",
    "dry_run_ok": True,
    "dry_run_tail": "",
    "plain_summary": "The bundle reads clean and the dry run passed.",
}


def _offers(tools: list[dict] | None) -> set[str]:
    return {t.get("function", {}).get("name", "") for t in tools or []}


def _is_reviewer(tools: list[dict] | None) -> bool:
    """Whether the request is the bundle_review child: its tools and output tool."""
    offered = _offers(tools)
    return "read_bundle" in offered and "final_result" in offered


def reply_for(messages: list[dict], tools: list[dict] | None = None) -> Reply:
    """Script the next assistant turn from the conversation's last message.

    A trailing tool message is echoed back verbatim as text (the turn's
    final answer once the tool result is in). A trailing user message with a
    directive becomes that tool call, a `!hold <seconds>` one a text reply that
    pauses mid-stream. Anything else gets a flat `ok`.
    """
    if not messages:
        return Reply(text="ok", tool_call=None)

    last = messages[-1]

    if last.get("role") == "tool" and _is_reviewer(tools):
        return Reply(text=None, tool_call=ToolCall("final_result", dict(_REVIEW)))

    if last.get("role") == "tool":
        # A `!hold <seconds>` line after the directive pauses the final answer too.
        prompt = next(
            (m for m in reversed(messages) if m.get("role") == "user"), {}
        ).get("content")
        hold, gate = next(
            (
                parsed
                for line in str(prompt or "").splitlines()[1:]
                if (parsed := _parse_hold_line(line))
            ),
            (None, None),
        )
        return Reply(text=last.get("content"), tool_call=None, hold=hold, gate=gate)

    if last.get("role") == "user":
        content = last.get("content") or ""
        parsed = _parse_hold_line(content.partition("\n")[0])
        if parsed is not None:
            hold, gate = parsed
            return Reply(text="held", tool_call=None, hold=hold, gate=gate)
        call = parse_directive(content)
        if call is not None:
            return Reply(text=None, tool_call=call)
        if _is_reviewer(tools):
            return Reply(text=None, tool_call=ToolCall("read_bundle", {}))

    return Reply(text="ok", tool_call=None)


# The token counts every reply reports, as a real OpenAI-compatible server would.
USAGE = {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}


def completion_body(reply: Reply, model: str) -> dict:
    """Render a non-streaming `chat.completion` body for `reply`."""
    message: dict[str, object] = {"role": "assistant", "content": reply.text}
    finish_reason = "stop"

    if reply.tool_call is not None:
        message["content"] = None
        message["tool_calls"] = [
            {
                "id": "call_1",
                "type": "function",
                "function": {
                    "name": reply.tool_call.name,
                    "arguments": json.dumps(reply.tool_call.arguments),
                },
            }
        ]
        finish_reason = "tool_calls"

    return {
        "id": "chatcmpl-fake",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
        "usage": USAGE,
    }


def completion_chunks(
    reply: Reply, model: str, *, include_usage: bool = False
) -> Iterator[str]:
    """Render `reply` as SSE `data:` lines, ending in `data: [DONE]`.

    ``include_usage`` adds the choice-less usage chunk before `[DONE]`, as
    `stream_options.include_usage` asks of a real server."""
    created = int(time.time())
    base = {
        "id": "chatcmpl-fake",
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
    }

    def chunk(delta: dict, finish_reason: str | None = None) -> str:
        payload = {
            **base,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
        }
        return f"data: {json.dumps(payload)}\n\n"

    yield chunk({"role": "assistant"})

    if reply.tool_call is not None:
        yield chunk(
            {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "call_1",
                        "type": "function",
                        "function": {
                            "name": reply.tool_call.name,
                            "arguments": json.dumps(reply.tool_call.arguments),
                        },
                    }
                ]
            }
        )
        yield chunk({}, "tool_calls")
    elif reply.hold is not None or reply.gate is not None:
        text = reply.text or ""
        half = len(text) // 2
        yield chunk({"content": text[:half]})
        if reply.gate is not None:
            _gate(reply.gate).wait(GATE_TIMEOUT)
        else:
            time.sleep(reply.hold or 0)
        yield chunk({"content": text[half:]})
        yield chunk({}, "stop")
    else:
        yield chunk({"content": reply.text})
        yield chunk({}, "stop")

    if include_usage:
        yield f"data: {json.dumps({**base, 'choices': [], 'usage': USAGE})}\n\n"
    yield "data: [DONE]\n\n"


class _Handler(BaseHTTPRequestHandler):
    # The test server hangs a `FakeEndpoint` on `server.endpoint`, the standalone and
    # compose servers have none.
    def _endpoint(self) -> Any:
        return getattr(self.server, "endpoint", None)

    def _send_json(self, payload: dict, status: int = 200) -> None:
        self._send_text(json.dumps(payload), status)

    def _send_text(self, text: str, status: int) -> None:
        data = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _trickle(self, part: str) -> None:
        """Send a reply slowly from `part` on, until the client hangs up."""
        head = b"HTTP/1.0 200 OK\r\nContent-Type: application/json\r\n"
        if part == "headers":
            rest = b"X-Slow: " + b"x" * 100
        else:
            head, rest = head + b"\r\n", b" " * 100
        try:
            self.wfile.write(head)
            for byte in rest:
                time.sleep(0.05)
                self.wfile.write(bytes([byte]))
        except OSError:
            return

    def do_GET(self) -> None:
        if self.path == "/health":
            self._send_json({"status": "ok"})
            return
        endpoint = self._endpoint()
        if self.path == "/v1/models" and endpoint is not None:
            endpoint.calls["n"] += 1
            endpoint.calls["auth"].append(self.headers.get("Authorization"))
            if endpoint.models_trickle is not None:
                self._trickle(endpoint.models_trickle)
                return
            if endpoint.models_status != 200:
                error = endpoint.models_error
                body = json.dumps({"error": {"message": error}}) if error else ""
                self._send_text(body, endpoint.models_status)
                return
            self._send_json({"object": "list", "data": endpoint.models})
            return
        if self.path == "/v1/models":
            model_entry = {"id": MODEL_ID, "object": "model", "owned_by": "fakellm"}
            self._send_json({"object": "list", "data": [model_entry]})
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:
        if self.path != "/v1/chat/completions":
            self.send_response(404)
            self.end_headers()
            return

        # A test double should fail loud on a malformed request (missing
        # Content-Length, a body that fails to parse, no `messages`) rather
        # than paper over a wiring bug with a green `ok` turn.
        length = int(self.headers["Content-Length"])
        raw = self.rfile.read(length)
        body = json.loads(raw)
        messages = body["messages"]
        model = body.get("model") or MODEL_ID
        endpoint = self._endpoint()
        if endpoint is not None:
            if body.get("max_tokens") == 1:
                endpoint.calls["probes"].append(model)
                endpoint.calls["auth"].append(self.headers.get("Authorization"))
            refusal = endpoint.probes.get(model)
            if refusal is not None:
                self._send_text(refusal, endpoint.probe_status)
                return
            if endpoint.probe_trickle is not None:
                self._trickle(endpoint.probe_trickle)
                return
        reply = reply_for(messages, body.get("tools"))

        if body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            if endpoint is not None and endpoint.stream_error:
                error = {"error": {"message": endpoint.stream_error}}
                self.wfile.write(f"data: {json.dumps(error)}\n\n".encode())
                return
            options = body.get("stream_options") or {}
            include_usage = options.get("include_usage") is True
            for piece in completion_chunks(reply, model, include_usage=include_usage):
                self.wfile.write(piece.encode("utf-8"))
            return

        self._send_json(completion_body(reply, model))

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        # One line per request to stderr, the behavior scripts driving the
        # compose service key off of.
        sys.stderr.write(f"fakellm: {self.address_string()} - {format % args}\n")


def serve(port: int = DEFAULT_PORT) -> None:
    server = ThreadingHTTPServer(("0.0.0.0", port), _Handler)
    server.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args()
    serve(args.port)


if __name__ == "__main__":
    main()
