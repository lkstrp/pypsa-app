"""The file-host ASGI app: one route, bytes only, headers from the detected type."""

from __future__ import annotations

import logging
import time
from contextlib import suppress
from functools import partial
from typing import TYPE_CHECKING, cast

import anyio
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.responses import PlainTextResponse, Response, StreamingResponse
from starlette.routing import Route

from pypsa_app.backend.errors import BlobCorruptError, UnavailableError
from pypsa_app.backend.filehost import zipstream  # noqa: F401 registers the zip opener
from pypsa_app.backend.filehost.display import (
    NetworkPolicy,
    content_disposition,
    decide,
    detect,
)
from pypsa_app.backend.filehost.ranges import parse_range
from pypsa_app.backend.filehost.sources import (
    ManifestGoneError,
    Opened,
    SourceGoneError,
    open_source,
)
from pypsa_app.backend.filehost.tokens import (
    TokenError,
    host_for,
    key_for,
    label_for,
    verify,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Generator

    from starlette.requests import Request

    from pypsa_app.backend.settings import FileHostKey

logger = logging.getLogger(__name__)

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


def _next_chunk(pieces: Generator[bytes]) -> bytes | None:
    return next(pieces, None)


async def _stream(pieces: Generator[bytes], opened: Opened) -> AsyncIterator[bytes]:
    """Drive a blocking iterator in worker threads, closing it there too.

    Closing from the event loop would block it on a bucket stream.
    """
    try:
        while True:
            chunk = await run_in_threadpool(_next_chunk, pieces)
            if chunk is None:
                return
            yield chunk
    finally:
        with anyio.CancelScope(shield=True), suppress(Exception):
            await run_in_threadpool(_close, pieces, opened)


def _close(pieces: Generator[bytes], opened: Opened) -> None:
    pieces.close()
    opened.close()


def create_file_host_app(
    *,
    base_url: str,
    app_origins: list[str],
    keys: list[FileHostKey],
    code_hosts: list[str],
    data_hosts: list[str],
) -> Starlette:
    policy = NetworkPolicy(tuple(app_origins), tuple(code_hosts), tuple(data_hosts))
    allowed_origins = set(app_origins)

    def base_headers(request: Request) -> dict[str, str]:
        # A no-cors load cached without CORS headers must not serve a later CORS fetch,
        # nor an iframe's inline response a top-level navigation.
        headers = {**SECURITY_HEADERS, "Vary": "Origin, Sec-Fetch-Dest"}
        origin = request.headers.get("origin")
        if origin in allowed_origins:
            headers["Access-Control-Allow-Origin"] = origin
            headers["Access-Control-Expose-Headers"] = (
                "Content-Range, Content-Length, Accept-Ranges"
            )
        return headers

    def refuse(request: Request, status: int, text: str) -> Response:
        return PlainTextResponse(
            text,
            status_code=status,
            headers={**base_headers(request), "Cache-Control": "no-store"},
        )

    async def serve(request: Request) -> Response:  # noqa: PLR0911
        token = request.path_params["token"]
        now = time.time()
        try:
            claims = verify(token, keys, now)
        except TokenError as e:
            if e.reason == "expired":
                return refuse(request, 410, "link expired")
            return refuse(request, 403, "invalid link")
        if request.path_params["filename"] != claims.filename:
            return refuse(request, 403, "invalid link")
        key = key_for(token, keys)
        # verify() already matched the kid, so the key exists.
        label = label_for(claims.source, cast("FileHostKey", key))
        if request.headers.get("host", "").lower() != host_for(base_url, label):
            return refuse(request, 403, "invalid host")

        try:
            opened = await run_in_threadpool(
                partial(open_source, claims.source, ranged="range" in request.headers)
            )
        except ManifestGoneError:
            return refuse(request, 410, "link expired")
        except SourceGoneError:
            return refuse(request, 404, "not found")
        except BlobCorruptError as e:
            logger.exception("blob %s does not match its digest", e.digest)
            return refuse(request, 502, "blob_corrupt")
        except UnavailableError as e:
            return refuse(request, 503, e.detail)

        # The response owns `opened` once built; until then any failure closes it.
        try:
            size = opened.size
            kind = detect(opened.head)
            rules = decide(
                kind, claims.as_, request.headers.get("sec-fetch-dest"), size, policy
            )
            headers = {
                **base_headers(request),
                "Content-Type": rules.content_type,
                "Content-Security-Policy": rules.csp,
                "Content-Disposition": content_disposition(
                    rules.disposition, claims.filename
                ),
                "Cache-Control": f"private, max-age={max(claims.exp - int(now), 0)}, "
                "immutable",
                "Accept-Ranges": "bytes",
            }
            byte_range = parse_range(request.headers.get("range"), size)
            if byte_range == "unsatisfiable":
                opened.close()
                return Response(
                    status_code=416,
                    headers={**headers, "Content-Range": f"bytes */{size}"},
                )
            status = 200
            start, end = 0, size - 1
            if byte_range is not None:
                status = 206
                start, end = byte_range
                headers["Content-Range"] = f"bytes {start}-{end}/{size}"
            headers["Content-Length"] = str(max(end - start + 1, 0))
            if request.method == "HEAD" or size == 0:
                opened.close()
                return Response(status_code=status, headers=headers)
            return StreamingResponse(
                _stream(opened.iter_range(start, end), opened),
                status_code=status,
                headers=headers,
            )
        except BaseException:
            opened.close()
            raise

    async def not_routed(request: Request, _exc: Exception) -> Response:
        return refuse(request, 404, "not found")

    async def bad_method(request: Request, _exc: Exception) -> Response:
        return refuse(request, 405, "method not allowed")

    return Starlette(
        routes=[Route("/{token}/{filename}", serve, methods=["GET", "HEAD"])],
        exception_handlers={404: not_routed, 405: bad_method},
    )
