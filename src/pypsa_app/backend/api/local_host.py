"""Local mode answers only requests addressed to a local host name.

Every local-mode request acts as the administrator, so a page whose domain is
rebound to 127.0.0.1 would otherwise drive the API from the same origin.
Starlette's `TrustedHostMiddleware` splits on `:` and so mishandles `[::1]`.
"""

from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send


def _hostname(scope: Scope) -> str | None:
    """Return the Host header without its port, lowercased, IPv6 kept in brackets."""
    for key, value in scope.get("headers", ()):
        if key == b"host":
            host: str = value.decode("latin-1").strip().lower()
            if host.startswith("["):
                end = host.find("]")
                return host[: end + 1] if end != -1 else None
            return host.split(":", 1)[0]
    return None


class LocalHostMiddleware:
    """Pure ASGI, so it refuses before routing or identity resolution."""

    def __init__(self, app: ASGIApp, allowed: frozenset[str]) -> None:
        self.app = app
        self.allowed = allowed

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan" or _hostname(scope) in self.allowed:
            await self.app(scope, receive, send)
            return
        response = PlainTextResponse("Invalid host header", status_code=400)
        await response(scope, receive, send)
