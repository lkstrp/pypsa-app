"""Local mode asks for this start's token, as other accounts and web pages reach it."""

import hmac
import logging
from pathlib import Path
from urllib.parse import quote, unquote_plus

from starlette._utils import get_route_path  # the path the router matches on
from starlette.requests import cookie_parser
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from pypsa_app.backend import local_instance
from pypsa_app.backend.api.no_store import API_PREFIX
from pypsa_app.backend.errors import LocalTokenRequiredError

TOKEN_PARAM = "token"  # noqa: S105 a parameter name
# No backslash, space or control character, which a browser can read as another host.
_URL_SAFE = "/?%:@!$&'()*+,;=-._~[]"


class LocalTokenMiddleware:
    """Pure ASGI, so it refuses before routing and covers streams."""

    def __init__(self, app: ASGIApp, *, token: str, data_dir: Path, port: int) -> None:
        self.app = app
        self.token = token
        self.data_dir = data_dir
        self.cookie = f"pypsa_app_local_{port}"

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if get_route_path(scope).startswith(API_PREFIX):
            if not self._authorized(scope):
                await self._refuse(scope, receive, send)
                return
        elif scope["type"] == "http" and scope["method"] == "GET":
            swap = self._swap(scope)
            if swap is not None:
                await swap(scope, receive, send)
                return
        await self.app(scope, receive, send)

    def _matches(self, value: str) -> bool:
        return hmac.compare_digest(
            value.encode("utf-8", "replace"), self.token.encode("ascii")
        )

    def _authorized(self, scope: Scope) -> bool:
        for key, raw in scope["headers"]:
            value = raw.decode("latin-1")
            if key == b"authorization":
                scheme, _, credential = value.partition(" ")
                if scheme.lower() == "bearer" and self._matches(credential.strip()):
                    return True
            elif key == b"cookie" and self._matches(
                cookie_parser(value).get(self.cookie, "")
            ):
                return True
        return False

    async def _refuse(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        error = LocalTokenRequiredError(
            "Open the link that pypsa-app printed in the terminal."
        )
        response = JSONResponse(error.body(), status_code=error.status_code)
        await response(scope, receive, send)

    def _swap(self, scope: Scope) -> Response | None:
        """Redirect a link carrying a token to the same address without it."""
        query = scope.get("query_string", b"").decode("latin-1")
        parts = query.split("&")
        values = [_token_value(p) for p in parts if _is_token(p)]
        if not values:
            return None
        path = quote(scope["raw_path"], safe=_URL_SAFE).lstrip("/")
        # One leading slash, so the target can never name a host.
        target = f"/{path}"
        rest = "&".join(p for p in parts if not _is_token(p))
        if rest:
            target += "?" + quote(rest.encode("latin-1"), safe=_URL_SAFE)
        response = Response(
            status_code=303,
            headers={
                "location": target,
                "cache-control": "no-store",
                "referrer-policy": "no-referrer",
            },
        )
        # The token first, which spends no link code.
        if any(
            self._matches(v) or local_instance.redeem_link_code(self.data_dir, v)
            for v in values
        ):
            response.set_cookie(
                self.cookie, self.token, path="/", httponly=True, samesite="strict"
            )
        return response


def _is_token(part: str) -> bool:
    """Whether a raw query part is the token, however its name is encoded."""
    return unquote_plus(part.partition("=")[0]) == TOKEN_PARAM


def _token_value(part: str) -> str:
    return unquote_plus(part.partition("=")[2])


class _RedactToken(logging.Filter):
    """Replaces the `token` query value in the arguments of an access line."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                _redacted(a) if isinstance(a, str) else a for a in record.args
            )
        return True


def _redacted(target: str) -> str:
    path, mark, query = target.partition("?")
    parts = [f"{TOKEN_PARAM}=***" if _is_token(p) else p for p in query.split("&")]
    return f"{path}{mark}{'&'.join(parts)}" if mark else target


_REDACT_TOKEN = _RedactToken()


def redact_access_log() -> None:
    """Keep the token out of Uvicorn's access log. Safe to call again."""
    logging.getLogger("uvicorn.access").addFilter(_REDACT_TOKEN)
