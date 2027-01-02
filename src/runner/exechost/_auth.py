"""The secret check, the body limit and the runtime guard of the exec host."""

import secrets
from collections.abc import Callable

from fastapi import Request
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from runner._errors import RuntimeUnavailableError
from runner.bodylimit import limit_body
from runner.exechost._wire import RUNTIME_HEADER, ErrorBody

MAX_BODY_BYTES = 16 * 1024 * 1024
_OPEN_PATH = "/health"

_UNAUTHORIZED = JSONResponse(
    ErrorBody(
        error="UnauthorizedError", detail="missing or invalid bearer secret"
    ).model_dump(),
    status_code=401,
    headers={"WWW-Authenticate": "Bearer"},
)
_TOO_LARGE = JSONResponse(
    ErrorBody(
        error="ExecutorError",
        detail=f"Request body too large. Maximum: {MAX_BODY_BYTES // 1024**2} MB",
    ).model_dump(),
    status_code=413,
)


class GuardMiddleware:
    """Checks the secret, then caps the body.

    Pure ASGI, since FastAPI reads a body before it runs any dependency.
    """

    def __init__(self, app: ASGIApp, secret: str) -> None:
        self.app = app
        self._secret = secret.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
        elif scope["path"] != _OPEN_PATH and not self._authorized(scope):
            await _UNAUTHORIZED(scope, receive, send)
        else:
            await limit_body(
                self.app,
                scope,
                receive,
                send,
                limit=MAX_BODY_BYTES,
                refuse=_TOO_LARGE,
            )

    def _authorized(self, scope: Scope) -> bool:
        authorization = Headers(scope=scope).get("authorization", "")
        scheme, _, token = authorization.partition(" ")
        return scheme.lower() == "bearer" and secrets.compare_digest(
            token.encode(), self._secret
        )


def runtime_dependency(runtime: str) -> Callable[[Request], None]:
    """Refuse a request whose `X-Exec-Runtime` names a runtime other than `runtime`.

    A request without the header passes; the client sends it whenever it was
    told which runtime to expect.
    """

    def require_runtime(request: Request) -> None:
        expected = request.headers.get(RUNTIME_HEADER)
        if expected is not None and expected != runtime:
            msg = f"exec host reports runtime {runtime}, expected {expected}"
            raise RuntimeUnavailableError(msg)

    return require_runtime
