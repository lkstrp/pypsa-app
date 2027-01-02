"""Scripted answers in place of `urlopen`, and a clock that sleeping advances."""

from __future__ import annotations

import io
import time
import urllib.error
import urllib.request
from email.message import Message
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import pytest


class FakeClock:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []
        monkeypatch.setattr(time, "monotonic", lambda: self.now)
        monkeypatch.setattr(time, "sleep", self._sleep)

    def _sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class Reply:
    """A 200 with `body`, which claims `length` bytes or breaks off after it."""

    status = 200

    def __init__(
        self, body: bytes, *, length: int | None = None, broken: bool = False
    ) -> None:
        self.headers = Message()
        if length is not None:
            self.headers["Content-Length"] = str(length)
        self._body = body
        self._broken = broken
        self._left = io.BytesIO(body)

    def __enter__(self) -> Reply:  # noqa: PYI034
        self._left = io.BytesIO(self._body)
        return self

    def __exit__(self, *_a: object) -> None:
        return None

    def read(self, size: int = -1) -> bytes:
        data = self._left.read(size)
        if self._broken and (size < 0 or not data):
            raise ConnectionResetError
        return data


def refusal(status: int, retry_after: str | None = None) -> urllib.error.HTTPError:
    headers = Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError(
        "http://fake", status, "refused", headers, io.BytesIO()
    )


def answers(
    monkeypatch: pytest.MonkeyPatch, *script: Any
) -> list[urllib.request.Request]:
    """Answer each call with the next of `script`, the last one from then on.

    An exception is raised and a function is called as `urlopen`. Return the calls.
    """
    calls: list[urllib.request.Request] = []

    def urlopen(request: urllib.request.Request, **kwargs: Any) -> Any:
        calls.append(request)
        step = script[min(len(calls), len(script)) - 1]
        if isinstance(step, BaseException):
            raise step
        return step if isinstance(step, Reply) else step(request, **kwargs)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return calls
