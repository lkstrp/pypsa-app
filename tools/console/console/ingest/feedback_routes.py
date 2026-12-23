"""The public `POST /api/feedback` route: token, caps and a per-IP rate limit.

The rate limit applies to untrusted reports only. A trusted report comes from a
hosted instance relaying all its users from one IP, and that instance limits
its own users.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hmac
import math
import time
from collections import deque
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError

from console.store.reports import FeedbackIn

if TYPE_CHECKING:
    from collections.abc import Callable

_CREATED = 201
_UNAUTHORIZED = 401
_TOO_LARGE = 413
_UNPROCESSABLE = 422
_TOO_MANY = 429

MAX_BODY_BYTES = 8 * 1024 * 1024
MAX_IMAGE_BYTES = 2 * 1024 * 1024
RATE_LIMIT = 10
RATE_WINDOW_S = 3600

_MAGIC = {"image/png": b"\x89PNG\r\n\x1a\n", "image/jpeg": b"\xff\xd8\xff"}

router = APIRouter()


class RateLimiter:
    """An in-memory sliding window of accepted reports per key."""

    def __init__(
        self,
        limit: int = RATE_LIMIT,
        window_s: float = RATE_WINDOW_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._limit = limit
        self._window = window_s
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}

    def retry_after(self, key: str) -> int | None:
        """Seconds until a slot frees up, or None when `key` is under the limit."""
        now = self._clock()
        hits = self._hits.get(key)
        if hits is None:
            return None
        while hits and hits[0] <= now - self._window:
            hits.popleft()
        if not hits:
            del self._hits[key]
            return None
        if len(hits) < self._limit:
            return None
        return max(1, math.ceil(hits[0] + self._window - now))

    def record(self, key: str) -> None:
        """Take a slot for `key`, dropping keys whose hits have all expired."""
        now = self._clock()
        for stale in [
            k
            for k, hits in self._hits.items()
            if k != key and hits[-1] <= now - self._window
        ]:
            del self._hits[stale]
        self._hits.setdefault(key, deque()).append(now)

    def release(self, key: str) -> None:
        """Give back the newest slot of `key` when its report was not stored."""
        hits = self._hits.get(key)
        if hits:
            hits.pop()
            if not hits:
                del self._hits[key]


def with_feedback_schemas(schema: dict[str, Any]) -> dict[str, Any]:
    """Add `FeedbackIn` and its nested models to the OpenAPI components."""
    spec = FeedbackIn.model_json_schema(ref_template=_REF)
    defs = spec.pop("$defs", {})
    schemas = schema.setdefault("components", {}).setdefault("schemas", {})
    for name, model in defs.items():
        schemas.setdefault(name, model)
    schemas["FeedbackIn"] = spec
    return schema


def _trusted(request: Request) -> bool:
    """Return True for the right bearer, False for none; any other bearer is a 401."""
    header = request.headers.get("authorization")
    if header is None:
        return False
    token = request.app.state.config.receiver_token
    scheme, _, supplied = header.partition(" ")
    if (
        token is not None
        and scheme.lower() == "bearer"
        and supplied
        and hmac.compare_digest(supplied.encode(), token.get_secret_value().encode())
    ):
        return True
    raise HTTPException(
        _UNAUTHORIZED, headers={"WWW-Authenticate": "Bearer"}, detail="unauthorized"
    )


async def _read_body(request: Request) -> bytes:
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise HTTPException(_TOO_LARGE, "body too large")
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY_BYTES:
            raise HTTPException(_TOO_LARGE, "body too large")
        chunks.append(chunk)
    return b"".join(chunks)


def _decode_images(report: FeedbackIn) -> list[bytes]:
    decoded: list[bytes] = []
    for image in report.images:
        try:
            data = base64.b64decode(image.data, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise HTTPException(_UNPROCESSABLE, "image is not valid base64") from exc
        if len(data) > MAX_IMAGE_BYTES:
            raise HTTPException(_TOO_LARGE, "image too large")
        if not data.startswith(_MAGIC[image.media_type]):
            raise HTTPException(_UNPROCESSABLE, "image does not match its media_type")
        decoded.append(data)
    return decoded


def _check_rate(limiter: RateLimiter, ip: str) -> None:
    retry_after = limiter.retry_after(ip)
    if retry_after is not None:
        raise HTTPException(
            _TOO_MANY, "rate limit reached", headers={"Retry-After": str(retry_after)}
        )


_REF = "#/components/schemas/{model}"


def _error(description: str) -> dict[str, str]:
    return {"description": description}


@router.post(
    "/api/feedback",
    status_code=_CREATED,
    # The body is parsed by hand (size caps before validation), so FastAPI
    # cannot derive the request schema itself.
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": {"$ref": _REF.format(model="FeedbackIn")}
                }
            },
        }
    },
    responses={
        _UNAUTHORIZED: _error("Bearer token given but wrong, or no token configured"),
        _TOO_LARGE: _error("Body over 8 MB or an image over 2 MB decoded"),
        _UNPROCESSABLE: _error("Bad shape, content type, base64 or image bytes"),
        _TOO_MANY: _error(
            "Rate limit reached (untrusted reports only); see the Retry-After header"
        ),
    },
)
async def post_feedback(request: Request) -> dict[str, str]:
    trusted = _trusted(request)
    limiter: RateLimiter = request.app.state.feedback_limiter
    ip = request.client.host if request.client else "unknown"
    if not trusted:
        _check_rate(limiter, ip)
    content_type = request.headers.get("content-type", "")
    if content_type.partition(";")[0].strip().lower() != "application/json":
        raise HTTPException(_UNPROCESSABLE, "Content-Type must be application/json")
    body = await _read_body(request)
    try:
        report = FeedbackIn.model_validate_json(body)
    except ValidationError as exc:
        raise RequestValidationError(
            exc.errors(include_url=False, include_context=False, include_input=False)
        ) from exc
    if not trusted:
        report.context.reporter = None
    decoded = _decode_images(report)
    # Re-check and take the slot with no await between, so parallel requests
    # that passed the first check cannot all get through.
    if not trusted:
        _check_rate(limiter, ip)
        limiter.record(ip)
    try:
        feedback_id: str = await asyncio.to_thread(
            request.app.state.feedback.add,
            report,
            trusted=trusted,
            decoded_images=decoded,
        )
    except BaseException:
        if not trusted:
            limiter.release(ip)
        raise
    return {"id": feedback_id}
