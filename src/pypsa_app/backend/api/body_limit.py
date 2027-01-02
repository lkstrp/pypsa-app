"""Request bodies are limited before routing, and large ones wait for a known caller.

FastAPI reads a body before it runs any dependency, so neither the sign-in check nor
a size check in a route can stop one.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass

from fastapi import Request
from python_multipart.multipart import parse_options_header
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from pypsa_app.backend.api.deps.auth import get_current_user_optional
from pypsa_app.backend.api.deps.run_token import require_run_token
from pypsa_app.backend.api.ratelimit import rate_limit_default
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import (
    DomainError,
    PayloadTooLargeError,
    UnsupportedMediaTypeError,
)
from pypsa_app.backend.services.accounts.auth import require_active
from pypsa_app.backend.settings import API_V1_PREFIX, Settings
from pypsa_app.backend.utils.uploads import max_upload_bytes
from runner.bodylimit import limit_body

_MIB = 1024 * 1024
DEFAULT_LIMIT = _MIB
# Room for the multipart framing and the path field beside a file of full size.
_FRAMING_ROOM = _MIB
_UTF8 = frozenset({b"utf-8", b"utf8"})


def _body_refusal(limit: int) -> str:
    return f"Request body too large. Maximum: {limit // _MIB} MB"


def _upload_refusal(limit: int) -> str:
    return f"File too large. Maximum: {(limit - _FRAMING_ROOM) // _MIB} MB"


def _active_user(request: Request, db: Session) -> object:
    return require_active(get_current_user_optional(request, db))


def _run_or_active_user(request: Request, db: Session) -> object:
    if request.headers.get("Authorization"):
        return require_run_token(request, db)
    return _active_user(request, db)


@dataclass(frozen=True)
class BodyGroup:
    """Routes that take more than `DEFAULT_LIMIT`, from a caller `caller` accepts.

    `routes` holds (method, path template) pairs. `caller` raises a `DomainError`.
    `mounted` is false where the deployment leaves the routes out, which then answer
    like any unrouted path.
    """

    routes: frozenset[tuple[str, str]]
    limit: Callable[[], int]
    caller: Callable[[Request, Session], object]
    refusal: Callable[[int], str] = _body_refusal
    mounted: Callable[[Settings], bool] = lambda _: True


UPLOADS = BodyGroup(
    routes=frozenset(
        {
            ("POST", f"{API_V1_PREFIX}/projects/{{project_id}}/networks/upload"),
            ("POST", f"{API_V1_PREFIX}/projects/{{project_id}}/workdir/files"),
        }
    ),
    # Read per request, since the setting is live.
    limit=lambda: max_upload_bytes() + _FRAMING_ROOM,
    caller=_active_user,
    refusal=_upload_refusal,
)
# Three screenshots in base64 come to about 9 MB.
FEEDBACK = BodyGroup(
    routes=frozenset({("POST", f"{API_V1_PREFIX}/feedback")}),
    limit=lambda: 16 * _MIB,
    caller=_active_user,
    mounted=lambda settings: settings.feedback_enabled,
)
_DOCUMENTS_PATH = f"{API_V1_PREFIX}/projects/{{project_id}}/documents"
# A document of 1 MiB as compact UTF-8 JSON, up to three times that when a client
# escapes its text, and the fields around it.
DOCUMENTS = BodyGroup(
    routes=frozenset(
        {("POST", _DOCUMENTS_PATH), ("PUT", f"{_DOCUMENTS_PATH}/{{document_id}}")}
    ),
    limit=lambda: 4 * _MIB,
    caller=_active_user,
)
# File lists of up to 100,000 entries with long paths.
STORE_LISTS = BodyGroup(
    routes=frozenset(
        {
            ("PUT", f"{API_V1_PREFIX}/store/pointers/{{name}}"),
            ("POST", f"{API_V1_PREFIX}/store/projects/{{project_id}}/snapshots"),
        }
    ),
    limit=lambda: 128 * _MIB,
    caller=_run_or_active_user,
    mounted=lambda settings: settings.store_bucket_enabled,
)
GROUPS: tuple[BodyGroup, ...] = (UPLOADS, FEEDBACK, DOCUMENTS, STORE_LISTS)


def _names_foreign_charset(scope: Scope) -> bool:
    """Whether a multipart request names a charset other than UTF-8 for its text.

    Starlette's form parser reads the header with the same function.
    """
    kind, options = parse_options_header(Headers(scope=scope).get("content-type"))
    return (
        kind.lower() == b"multipart/form-data"
        and options.get(b"charset", b"utf-8").lower() not in _UTF8
    )


def _answer(error: DomainError) -> JSONResponse:
    return JSONResponse(
        error.body(), status_code=error.status_code, headers=error.headers
    )


def _check_caller(group: BodyGroup, scope: Scope) -> None:
    # Closed before the body is read, so a slow upload holds no pooled connection.
    with new_session() as db:
        # Its own state, so the route checks the sign-in again after the read.
        group.caller(Request({**scope, "state": {}}), db)


async def _counted(refusal: DomainError, scope: Scope) -> DomainError:
    """Count a refused caller by client IP, since routing never does.

    Returns the rate limiter's own refusal once the limit is spent.
    """
    try:
        await rate_limit_default(Request(scope), None)
    except DomainError as error:
        return error
    return refusal


class BodyLimitMiddleware:
    """Pure ASGI, so it refuses while the body is read and before any route code."""

    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self.app = app
        self._patterns = [
            (method, re.compile(re.sub(r"\{\w+\}", "[^/]+", template)), group)
            for group in GROUPS
            if group.mounted(settings)
            for method, template in group.routes
        ]

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if _names_foreign_charset(scope):
            refusal = _answer(UnsupportedMediaTypeError("Multipart text must be UTF-8"))
            await refusal(scope, receive, send)
            return
        group = self._group_of(scope)
        if group is None:
            app, limit, text = self.app, DEFAULT_LIMIT, _body_refusal(DEFAULT_LIMIT)
        else:
            app, limit = self._for_known_caller(group), group.limit()
            text = group.refusal(limit)
        await limit_body(
            app,
            scope,
            receive,
            send,
            limit=limit,
            refuse=_answer(PayloadTooLargeError(text)),
        )

    def _group_of(self, scope: Scope) -> BodyGroup | None:
        for method, pattern, group in self._patterns:
            if scope["method"] == method and pattern.fullmatch(scope["path"]):
                return group
        return None

    def _for_known_caller(self, group: BodyGroup) -> ASGIApp:
        async def app(scope: Scope, receive: Receive, send: Send) -> None:
            try:
                await run_in_threadpool(_check_caller, group, scope)
            except DomainError as error:
                refusal = await _counted(error, scope)
                await _answer(refusal)(scope, receive, send)
                return
            await self.app(scope, receive, send)

        return app
