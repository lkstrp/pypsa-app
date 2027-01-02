"""Refuse an HTTP request body over a limit while it is read."""

import contextlib

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

__all__ = ["limit_body"]


class _BodyTooLargeError(Exception):
    """Stops the app's read at the chunk that crosses the limit."""


def _declared_length(scope: Scope) -> int | None:
    try:
        return int(Headers(scope=scope).get("content-length", ""))
    except ValueError:
        return None


async def limit_body(
    app: ASGIApp,
    scope: Scope,
    receive: Receive,
    send: Send,
    *,
    limit: int,
    refuse: ASGIApp,
) -> None:
    """Run `app`, or answer with `refuse` once the body exceeds `limit` bytes.

    A declared length over the limit is refused unread. Once `app` has started its
    response, an overflow reaches it as a disconnect and `refuse` stays out.
    """
    declared = _declared_length(scope)
    if declared is not None and declared > limit:
        await refuse(scope, receive, send)
        return

    received = 0
    overflowed = False
    started = False

    async def counted_receive() -> Message:
        nonlocal received, overflowed
        if not overflowed:
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
            if received <= limit:
                return message
            overflowed = True
        if started:
            return {"type": "http.disconnect"}
        raise _BodyTooLargeError

    async def guarded_send(message: Message) -> None:
        nonlocal started
        # FastAPI answers a failed body read with its own 400, which `refuse` replaces.
        if overflowed and not started:
            return
        started = True
        await send(message)

    with contextlib.suppress(_BodyTooLargeError):
        await app(scope, counted_receive, guarded_send)
    if overflowed and not started:
        await refuse(scope, receive, send)
