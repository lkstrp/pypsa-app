"""A presigned URL that fails, and the check that its signature stays out."""

from __future__ import annotations

import email.message
import io
import secrets
import traceback
import urllib.error
import urllib.request
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import pytest

FAILURES = ("refused", "unreachable", "invalid_url")


def failing_url(failure: str, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str]:
    """Return a presigned URL whose request fails as `failure`, and its signature."""
    signature = secrets.token_hex(16)
    url = f"http://127.0.0.1:1/bucket/blob?X-Amz-Signature={signature}"
    if failure == "invalid_url":
        # http.client refuses the space and quotes the path with its query.
        return f"{url} x", signature

    def fail(request: urllib.request.Request, **_k: object) -> None:
        if failure == "unreachable":
            reason = "connection refused"
            raise urllib.error.URLError(reason)
        raise urllib.error.HTTPError(
            request.full_url, 403, "Forbidden", email.message.Message(), io.BytesIO()
        )

    monkeypatch.setattr(urllib.request, "urlopen", fail)
    return url, signature


def assert_unsigned(error: BaseException, signature: str) -> None:
    """The error names host and path, and no printed form of it has the query."""
    assert "127.0.0.1:1/bucket/blob" in str(error)
    printed = "".join(traceback.format_exception(error))
    assert "X-Amz-Signature" not in printed
    assert signature not in printed
