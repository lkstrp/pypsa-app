"""A write from another site is refused before anything else happens."""

import logging
from pathlib import Path

import pytest
from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient

from pypsa_app.backend import local_instance
from pypsa_app.backend.main import create_app
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.support.app import LOCAL_BASE_URL, build_authenticated, build_both_modes
from tests.support.settings import settings_override

UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}
FOREIGN = "http://evil.example"
APP = "https://app.example.com"
LISTED = "https://listed.example.com"
REFUSAL = "This request came from another site. Open the app at its own address."
# Needs no database or session, and answers 204 once it is reached.
LOGOUT = f"{API_V1_PREFIX}/auth/logout"


def _client(cors_origins: str = LISTED) -> TestClient:
    app = build_authenticated(app={"base_url": APP, "cors_origins": cors_origins})
    return TestClient(app, base_url=LOCAL_BASE_URL)


def test_every_write_route_of_both_modes_refuses_a_foreign_origin(
    tmp_path: Path,
) -> None:
    for mode, app in build_both_modes(tmp_path).items():
        client = TestClient(app, base_url=LOCAL_BASE_URL, raise_server_exceptions=False)
        writes = [
            (method, route.path.replace("{", "").replace("}", ""))
            for route in iter_route_contexts(app.routes)
            for method in (route.methods or set()) & UNSAFE
        ]
        assert len(writes) > 20, mode
        for method, path in writes:
            response = client.request(method, path, headers={"origin": FOREIGN})
            assert response.status_code == 403, (mode, method, path)


def test_a_local_app_answers_a_foreign_write_before_asking_for_its_token(
    tmp_path: Path,
) -> None:
    local_instance.write_token(tmp_path)
    settings = settings_override(mode="local", app={"data_dir": str(tmp_path)})
    client = TestClient(
        create_app(settings, serve_file_host=False), base_url=LOCAL_BASE_URL
    )
    path = f"{API_V1_PREFIX}/projects/"

    assert client.post(path, headers={"origin": FOREIGN}).status_code == 403
    assert client.post(path).status_code == 401


@pytest.mark.parametrize(
    "headers",
    [
        {"sec-fetch-site": "cross-site"},
        {"sec-fetch-site": "same-site"},
        {"sec-fetch-site": "cross-site", "origin": "http://localhost"},
        {"origin": FOREIGN},
        {"origin": "null"},
        {"origin": "http://["},
        {"origin": "http://localhost:81"},
        {"origin": FOREIGN, "authorization": "Bearer "},
        {"origin": FOREIGN, "authorization": "Basic dXNlcjpwdw=="},
    ],
    ids=[
        "cross-site",
        "same-site",
        "cross-site-beats-host",
        "foreign-origin",
        "null-origin",
        "unparsable-origin",
        "other-port",
        "empty-bearer",
        "basic",
    ],
)
def test_a_logout_from_another_site_is_refused_and_sets_no_cookie(
    headers: dict[str, str],
) -> None:
    response = _client().post(LOGOUT, headers=headers)

    assert response.status_code == 403
    assert response.json() == {"detail": REFUSAL}
    assert "set-cookie" not in response.headers


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"sec-fetch-site": "same-origin"},
        {"sec-fetch-site": "none"},
        {"origin": "http://LocalHost"},
        {"origin": APP},
        {"origin": APP, "sec-fetch-site": "same-site"},
        {"origin": LISTED, "sec-fetch-site": "cross-site"},
        {"origin": FOREIGN, "authorization": "Bearer run-token"},
    ],
    ids=[
        "no-headers",
        "same-origin",
        "none",
        "origin-is-host",
        "base-url",
        "base-url-same-site",
        "listed-cors",
        "bearer",
    ],
)
def test_an_own_or_listed_or_scripted_write_gets_through(
    headers: dict[str, str],
) -> None:
    assert _client().post(LOGOUT, headers=headers).status_code == 204


def test_a_wildcard_cors_setting_lets_no_foreign_write_through() -> None:
    response = _client("*").post(LOGOUT, headers={"origin": FOREIGN})

    assert response.status_code == 403


def test_a_bearer_header_does_not_carry_a_cookie_past_a_wildcard() -> None:
    headers = {
        "origin": FOREIGN,
        "authorization": "Bearer x",
        "cookie": "session=victim",
    }

    assert _client("*").post(LOGOUT, headers=headers).status_code == 403


def test_a_foreign_read_is_not_refused() -> None:
    response = _client().get(
        f"{API_V1_PREFIX}/openapi.json",
        headers={"origin": FOREIGN, "sec-fetch-site": "cross-site"},
    )

    assert response.status_code == 200


def test_a_refusal_logs_what_an_operator_needs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = _client()

    with caplog.at_level(logging.WARNING):
        client.post(LOGOUT, headers={"origin": FOREIGN})

    [record] = [r for r in caplog.records if r.name.endswith("cross_site")]
    assert record.levelno == logging.WARNING
    assert (record.method, record.path, record.origin) == ("POST", LOGOUT, FOREIGN)
