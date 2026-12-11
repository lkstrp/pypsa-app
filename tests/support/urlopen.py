"""A ``urllib.request.urlopen`` fake that answers 429 a set number of times."""

from __future__ import annotations

import email.message
import io
import urllib.error
import urllib.request
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

    import pytest


class _Ok:
    status = 200

    def __init__(self, headers: email.message.Message) -> None:
        self.headers = headers

    def __enter__(self) -> _Ok:  # noqa: PYI034
        return self

    def __exit__(self, *_a: object) -> None:
        return None

    def read(self) -> bytes:
        return b"{}"


def rate_limited_urlopen(
    monkeypatch: pytest.MonkeyPatch,
    *,
    rejections: int,
    retry_after: int | str,
    headers: Mapping[str, str] | None = None,
) -> list[urllib.request.Request]:
    """Patch ``urlopen`` to raise 429 ``rejections`` times, then answer 200."""
    calls: list[urllib.request.Request] = []

    def urlopen(request: urllib.request.Request, **_k: object) -> _Ok:
        calls.append(request)
        if len(calls) <= rejections:
            limited = email.message.Message()
            limited["Retry-After"] = str(retry_after)
            raise urllib.error.HTTPError(
                request.full_url, 429, "Too Many Requests", limited, io.BytesIO(b"")
            )
        ok = email.message.Message()
        for name, value in (headers or {}).items():
            ok[name] = value
        return _Ok(ok)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return calls
