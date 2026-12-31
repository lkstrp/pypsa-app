"""Writes and SSO starts are refused when another site sends them."""

import logging
from urllib.parse import urlsplit

from fastapi import Request
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from pypsa_app.backend.errors import ForbiddenError

logger = logging.getLogger(__name__)

_UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_REFUSAL = "This request came from another site. Open the app at its own address."


class CrossSiteMiddleware:
    """Pure ASGI, so it refuses before routing, token checks and rate limits."""

    def __init__(self, app: ASGIApp, trusted: frozenset[str]) -> None:
        self.app = app
        self.trusted = trusted

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or self._allowed(scope):
            await self.app(scope, receive, send)
            return
        logger.warning(
            "Cross-site request refused",
            extra={
                "method": scope["method"],
                "path": scope["path"],
                "origin": Headers(scope=scope).get("origin"),
            },
        )
        error = ForbiddenError(_REFUSAL)
        response = JSONResponse(error.body(), status_code=error.status_code)
        await response(scope, receive, send)

    def _allowed(self, scope: Scope) -> bool:
        if scope["method"] not in _UNSAFE_METHODS:
            return True
        headers = Headers(scope=scope)
        # Routes check the token, and a `*` CORS setting lets any page send the header
        # beside a cookie.
        scheme, _, credential = headers.get("authorization", "").partition(" ")
        if (
            scheme.lower() == "bearer"
            and credential.strip()
            and "cookie" not in headers
        ):
            return True
        origin = headers.get("origin")
        if origin in self.trusted:
            return True
        site = headers.get("sec-fetch-site")
        if site is not None:
            # Not `same-site`, as `SameSite=Lax` sends a sibling subdomain the cookie.
            return site in {"same-origin", "none"}
        # Plain-http addresses get no `Sec-Fetch-*`, and scripts send neither header.
        return origin is None or _names_host(origin, headers.get("host", ""))


def _names_host(origin: str, host: str) -> bool:
    """Whether the host and port of `origin` are those of the `Host` header."""
    try:
        netloc = urlsplit(origin).netloc
    except ValueError:
        return False
    return bool(netloc) and netloc.lower() == host.lower()


def require_navigation(request: Request) -> None:
    """Refuse a GET that a page sends as an image or a fetch instead of opening it."""
    if request.headers.get("sec-fetch-dest", "document") != "document":
        raise ForbiddenError(_REFUSAL)
