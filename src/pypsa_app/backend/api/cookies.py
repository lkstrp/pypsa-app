"""The session and OIDC state cookies, the HTTP face of identity."""

from urllib.parse import urlparse
from uuid import UUID

from fastapi import Request, Response

from pypsa_app.backend.auth.session import get_session_store
from pypsa_app.backend.settings import SESSION_COOKIE_NAME, settings

STATE_COOKIE_NAME = "pypsa_oidc_state"
STATE_COOKIE_MAX_AGE = 600


def cookie_secure(base_url: str | None) -> bool:
    """Whether a cookie must be Secure. Off only for localhost dev.

    No `base_url` is a local app served over plain http, so off too.
    """
    if not base_url:
        return False
    is_localhost = urlparse(base_url).hostname in ("localhost", "127.0.0.1", "::1")
    return not is_localhost


def _cookie_name(base: str) -> str:
    """Prefix `__Host-` where Secure, so a sibling subdomain cannot plant the cookie."""
    return f"__Host-{base}" if cookie_secure(settings.app.base_url) else base


def session_cookie_name() -> str:
    """Return the name the session cookie goes by in this deployment."""
    return _cookie_name(SESSION_COOKIE_NAME)


def state_cookie_name() -> str:
    """Return the name the OIDC state cookie goes by in this deployment."""
    return _cookie_name(STATE_COOKIE_NAME)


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


def attach_state_cookie[R: Response](response: R, state: str) -> R:
    """Carry the OIDC flow's state to the callback for ten minutes."""
    response.set_cookie(
        key=state_cookie_name(),
        value=state,
        httponly=True,
        secure=cookie_secure(settings.app.base_url),
        samesite="lax",
        max_age=STATE_COOKIE_MAX_AGE,
    )
    return response


def clear_state_cookie[R: Response](response: R) -> R:
    """Delete the state cookie with the same attributes attach set."""
    response.delete_cookie(
        key=state_cookie_name(),
        path="/",
        httponly=True,
        secure=cookie_secure(settings.app.base_url),
        samesite="lax",
    )
    return response


def request_state(request: Request) -> str | None:
    """Return the OIDC state the request's cookie carries, if any."""
    return request.cookies.get(state_cookie_name())
