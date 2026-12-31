"""A store that answers 429 a number of times before it accepts a call."""

from __future__ import annotations

import io
import urllib.error
import urllib.request
from email.message import Message
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import pytest


class _Ok:
    status = 200

    def __init__(self, body: bytes) -> None:
        self.headers = Message()
        self._body = body

    def __enter__(self) -> _Ok:  # noqa: PYI034
        return self

    def __exit__(self, *_a: object) -> None:
        return None

    def read(self) -> bytes:
        return self._body


def rate_limited(
    monkeypatch: pytest.MonkeyPatch, answers: int, body: bytes = b"{}"
) -> list[urllib.request.Request]:
    """Refuse the first `answers` calls, then answer `body`; return the calls made."""
    calls: list[urllib.request.Request] = []

    def urlopen(request: urllib.request.Request, **_k: object) -> _Ok:
        calls.append(request)
        if len(calls) <= answers:
            headers = Message()
            headers["Retry-After"] = "0"
            raise urllib.error.HTTPError(
                request.full_url, 429, "Too Many Requests", headers, io.BytesIO(b"")
            )
        return _Ok(body)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return calls
