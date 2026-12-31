"""The session cookie, the HTTP face of identity."""

from urllib.parse import urlparse
from uuid import UUID

from fastapi import Request, Response

from pypsa_app.backend.auth.session import get_session_store
from pypsa_app.backend.settings import SESSION_COOKIE_NAME, settings


def cookie_secure(base_url: str | None) -> bool:
    """Whether a cookie must be Secure. Off only for localhost dev.

    No `base_url` is a local app served over plain http, so off too.
    """
    if not base_url:
        return False
    is_localhost = urlparse(base_url).hostname in ("localhost", "127.0.0.1", "::1")
    return not is_localhost


def session_cookie_name() -> str:
    """Prefix `__Host-` where Secure, so a sibling subdomain cannot plant the cookie."""
    if cookie_secure(settings.app.base_url):
        return f"__Host-{SESSION_COOKIE_NAME}"
    return SESSION_COOKIE_NAME


def request_session_id(request: Request) -> str | None:
    """Return the session id the request's cookie carries, if any."""
    return request.cookies.get(session_cookie_name())


def attach_session_cookie[R: Response](response: R, user_id: UUID) -> R:
    """Set the session cookie, with no Max-Age so the Redis TTL is the sole expiry."""
    session_id = get_session_store().create_session(user_id)
    response.set_cookie(
        key=session_cookie_name(),
        value=session_id,
        httponly=True,
        secure=cookie_secure(settings.app.base_url),
        samesite="lax",
    )
    return response


def clear_session_cookie[R: Response](response: R) -> R:
    """Delete the session cookie with the same attributes attach set."""
    response.delete_cookie(
        key=session_cookie_name(),
        path="/",
        httponly=True,
        secure=cookie_secure(settings.app.base_url),
        samesite="lax",
    )
    return response
