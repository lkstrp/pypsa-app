"""The run side's `HttpStore` over the app's real routes, in one process."""

from __future__ import annotations

import io
import threading
import time
import urllib.request
from contextlib import contextmanager
from email.message import Message
from typing import TYPE_CHECKING
from urllib.parse import urlsplit
from urllib.response import addinfourl

import anyio.from_thread
import requests
from fastapi.testclient import TestClient
from limits.aio.storage import memory as limits_memory

if TYPE_CHECKING:
    from collections.abc import Iterator

    import pytest
    from fastapi import FastAPI

# `base_url` reads any host but loopback as https.
HOST = "testserver"


class WireClock:
    """A clock for `time.time` and `time.monotonic` that only a sleep moves.

    A sleep moves it to its own end at least, so parallel waits do not add up.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._yield = time.sleep
        self._lock = threading.Lock()
        self.ahead = 0.0
        # Mid-minute, so a burst does not straddle a window of the limiter.
        wall = time.time() // 60 * 60 + 30
        monotonic = time.monotonic()
        monkeypatch.setattr(time, "time", lambda: wall + self.ahead)
        monkeypatch.setattr(time, "monotonic", lambda: monotonic + self.ahead)
        monkeypatch.setattr(time, "sleep", self._sleep)
        # Over the suite's frozen limiter clock.
        monkeypatch.setattr(limits_memory, "time", time)

    def _sleep(self, seconds: float) -> None:
        end = self.ahead + seconds
        # Lets the other threads reach their own sleep first.
        self._yield(0.001)
        with self._lock:
            self.ahead = max(self.ahead, end)


class StoreWire(urllib.request.BaseHandler):
    """Sends urllib's calls to the app or the bucket and records them."""

    # Ahead of the stock handlers, which would open a real connection.
    handler_order = 100

    def __init__(self, client: TestClient) -> None:
        self._client = client
        self._lock = threading.Lock()
        # The status of every call to the app.
        self.statuses: list[int] = []
        # The digest of every object the bucket took.
        self.puts: list[str] = []
        self._puts_left: int | None = None

    def cut_after(self, puts: int) -> None:
        """Let `puts` more objects through, then break every connection."""
        self._puts_left = puts

    def mend(self) -> None:
        self._puts_left = None

    def _admit(self, method: str) -> None:
        with self._lock:
            if self._puts_left is None:
                return
            if self._puts_left == 0:
                raise ConnectionResetError
            if method == "PUT":
                self._puts_left -= 1

    def default_open(self, request: urllib.request.Request) -> addinfourl:
        method, url = request.get_method(), request.full_url
        self._admit(method)
        headers = dict(request.header_items())
        data = request.data.read() if hasattr(request.data, "read") else request.data
        parts = urlsplit(url)
        if parts.netloc == HOST:
            answer = self._client.request(method, url, headers=headers, content=data)
            self.statuses.append(answer.status_code)
        else:
            assert "Authorization" not in headers, "a token was sent to the bucket"
            # urllib adds it to a body, and moto then stores nothing.
            headers.pop("Content-type", None)
            answer = requests.request(
                method, url, headers=headers, data=data, timeout=30
            )
            if method == "PUT" and answer.ok:
                self.puts.append(parts.path.rsplit("/", 1)[-1])
        message = Message()
        for name, value in answer.headers.items():
            message[name] = value
        response = addinfourl(
            io.BytesIO(answer.content), message, url, answer.status_code
        )
        response.msg = "OK"
        return response


@contextmanager
def store_wire(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> Iterator[StoreWire]:
    """Install a `StoreWire` to `app` as urllib's opener."""
    # The limiter's counters need one event loop across requests.
    with anyio.from_thread.start_blocking_portal() as portal:
        client = TestClient(app, base_url=f"https://{HOST}", follow_redirects=False)
        client.portal = portal
        wire = StoreWire(client)
        monkeypatch.setattr(urllib.request, "_opener", None)
        urllib.request.install_opener(urllib.request.build_opener(wire))
        yield wire
