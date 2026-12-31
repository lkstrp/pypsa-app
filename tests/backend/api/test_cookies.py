"""The session and state cookie helpers, on a bare Response."""

import uuid

import pytest
from fastapi import Response

from pypsa_app.backend.api import cookies
from pypsa_app.backend.settings import SESSION_COOKIE_NAME
from tests.support.fakes.session_store import FakeSessionStore
from tests.support.settings import settings_override


@pytest.mark.parametrize(
    ("base_url", "secure"),
    [
        ("http://localhost:8000", False),
        ("http://127.0.0.1", False),
        ("http://[::1]:8000", False),
        ("https://app.example.com", True),
        (None, False),
    ],
)
def test_cookies_are_secure_off_localhost(
    base_url: str | None, *, secure: bool
) -> None:
    assert cookies.cookie_secure(base_url) is secure


def test_attach_session_cookie(fake_session_store: FakeSessionStore) -> None:
    res = cookies.attach_session_cookie(Response(), uuid.uuid4())
    header = res.headers["set-cookie"].lower()
    (sid,) = fake_session_store._sessions
    assert f"{SESSION_COOKIE_NAME}={sid}".lower() in header
    assert "httponly" in header
    assert "samesite=lax" in header
    assert "max-age" not in header
    assert "expires" not in header


def test_clear_session_cookie_keeps_attributes() -> None:
    header = cookies.clear_session_cookie(Response()).headers["set-cookie"].lower()
    assert f"{SESSION_COOKIE_NAME}=" in header
    assert "httponly" in header
    assert "samesite=lax" in header
    assert "max-age=0" in header


def _set_and_delete_headers() -> list[str]:
    """The Set-Cookie of each attach and clear helper, session before state."""
    return [
        res.headers["set-cookie"]
        for res in (
            cookies.attach_session_cookie(Response(), uuid.uuid4()),
            cookies.clear_session_cookie(Response()),
            cookies.attach_state_cookie(Response(), "state"),
            cookies.clear_state_cookie(Response()),
        )
    ]


@pytest.mark.usefixtures("fake_session_store")
def test_an_https_deployment_prefixes_both_cookies_with_host() -> None:
    """A browser takes a `__Host-` cookie, or its deletion, only Secure, on Path=/."""
    settings_override(app={"base_url": "https://app.example.com"})

    headers = _set_and_delete_headers()

    assert [header.split("=", 1)[0] for header in headers] == [
        "__Host-pypsa_session",
        "__Host-pypsa_session",
        "__Host-pypsa_oidc_state",
        "__Host-pypsa_oidc_state",
    ]
    for header in headers:
        attributes = header.lower().split("; ")[1:]
        assert {"secure", "path=/", "httponly", "samesite=lax"} <= set(attributes)
        assert not any(a.startswith("domain") for a in attributes)


@pytest.mark.usefixtures("fake_session_store")
def test_a_localhost_deployment_keeps_the_plain_cookie_names() -> None:
    settings_override(app={"base_url": "http://localhost:8000"})

    headers = _set_and_delete_headers()

    assert [header.split("=", 1)[0] for header in headers] == [
        "pypsa_session",
        "pypsa_session",
        "pypsa_oidc_state",
        "pypsa_oidc_state",
    ]
    assert not any("secure" in header.lower() for header in headers)
