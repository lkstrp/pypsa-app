"""`limit_body` refuses a body while it is read."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from starlette.responses import PlainTextResponse

from runner.bodylimit import limit_body

if TYPE_CHECKING:
    from starlette.types import ASGIApp, Message, Receive, Scope, Send

LIMIT = 10
REFUSAL = PlainTextResponse("too large", status_code=413)


class Wire:
    """A client that sends `chunks` and records what it is answered."""

    def __init__(self, *chunks: bytes, declared: str | None = None) -> None:
        self.chunks = list(chunks)
        self.reads = 0
        self.sent: list[Message] = []
        headers = [] if declared is None else [(b"content-length", declared.encode())]
        self.scope: Scope = {
            "type": "http",
            "method": "POST",
            "path": "/",
            "headers": headers,
        }

    async def receive(self) -> Message:
        self.reads += 1
        chunk = self.chunks.pop(0)
        return {"type": "http.request", "body": chunk, "more_body": bool(self.chunks)}

    async def send(self, message: Message) -> None:
        self.sent.append(message)

    @property
    def statuses(self) -> list[int]:
        return [m["status"] for m in self.sent if m["type"] == "http.response.start"]

    async def run(self, app: ASGIApp) -> None:
        await limit_body(
            app, self.scope, self.receive, self.send, limit=LIMIT, refuse=REFUSAL
        )


class Reader:
    """An app that reads the whole body, then answers 200."""

    def __init__(self) -> None:
        self.seen: list[bytes] = []

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        more = True
        while more:
            message = await receive()
            self.seen.append(message["body"])
            more = message["more_body"]
        await PlainTextResponse("ok")(scope, receive, send)


async def test_a_declared_length_over_the_limit_is_refused_unread() -> None:
    wire, app = Wire(b"x" * 11, declared="11"), Reader()
    await wire.run(app)

    assert wire.statuses == [413]
    assert wire.reads == 0
    assert app.seen == []


@pytest.mark.parametrize("declared", [None, "3", "many"])
async def test_the_crossing_chunk_never_reaches_the_app(declared: str | None) -> None:
    wire, app = Wire(b"12345", b"67890", b"x", b"y", declared=declared), Reader()
    await wire.run(app)

    assert wire.statuses == [413]
    assert app.seen == [b"12345", b"67890"]
    assert wire.reads == 3


@pytest.mark.parametrize("declared", [None, "10"])
async def test_a_body_of_exactly_the_limit_passes(declared: str | None) -> None:
    wire, app = Wire(b"12345", b"67890", declared=declared), Reader()
    await wire.run(app)

    assert wire.statuses == [200]
    assert app.seen == [b"12345", b"67890"]


async def test_an_app_that_answers_the_read_error_itself_still_yields_the_413() -> None:
    reader = Reader()

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await reader(scope, receive, send)
        except Exception:  # noqa: BLE001 stands in for FastAPI's catch-all 400
            await PlainTextResponse("bad", status_code=400)(scope, receive, send)

    wire = Wire(b"x" * 11)
    await wire.run(app)

    assert wire.statuses == [413]
    assert wire.sent[-1]["body"] == b"too large"


async def test_an_overflow_after_the_response_started_is_a_disconnect() -> None:
    got: list[Any] = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        got.append(await receive())
        got.append(await receive())
        await send({"type": "http.response.body", "body": b"end"})

    wire = Wire(b"x" * 11, b"more")
    await wire.run(app)

    assert [message["type"] for message in got] == ["http.disconnect"] * 2
    assert wire.statuses == [200]
    assert wire.sent[-1]["body"] == b"end"


async def test_an_error_of_the_app_itself_propagates() -> None:
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        msg = "broken"
        raise RuntimeError(msg)

    wire = Wire(b"x")
    with pytest.raises(RuntimeError, match="broken"):
        await wire.run(app)
    assert wire.sent == []
