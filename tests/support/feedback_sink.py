"""A stub feedback sink: a threaded HTTP server on 127.0.0.1 that records requests."""

import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest


@dataclass
class RecordedRequest:
    path: str
    headers: dict[str, str]
    body: Any


@dataclass
class StubSink:
    """Records every POST and replies with the configured status, headers, body."""

    url: str
    requests: list[RecordedRequest] = field(default_factory=list)
    status: int = 201
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b'{"id": "11111111-1111-1111-1111-111111111111"}'


def _handler(sink: StubSink) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            sink.requests.append(
                RecordedRequest(
                    path=self.path,
                    headers={k.lower(): v for k, v in self.headers.items()},
                    body=json.loads(raw),
                )
            )
            self.send_response(sink.status)
            if sink.body:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(sink.body)))
            for name, value in sink.headers.items():
                self.send_header(name, value)
            self.end_headers()
            if sink.body:
                self.wfile.write(sink.body)

        def log_message(self, *_args: object) -> None:
            pass

    return Handler


@pytest.fixture
def stub_sink() -> Iterator[StubSink]:
    sink = StubSink(url="")
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(sink))
    sink.url = f"http://127.0.0.1:{server.server_port}/api/feedback"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield sink
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
