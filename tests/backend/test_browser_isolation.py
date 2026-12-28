"""No page may frame the app, and no other origin may call it unless named."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Response

from pypsa_app.backend import spa
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.support.app import LOCAL_BASE_URL, build, build_authenticated

# Needs no database.
OPENAPI = f"{API_V1_PREFIX}/openapi.json"
UNKNOWN = f"{API_V1_PREFIX}/no-such-route"
ORIGIN = "http://localhost:5173"
OTHER_ORIGIN = "http://evil.example"


def _assert_no_cors(client: TestClient) -> None:
    response = client.get(OPENAPI, headers={"origin": ORIGIN})
    preflight = _preflight(client, ORIGIN)

    assert response.status_code == 200
    assert _cors_headers(response) == []
    assert _cors_headers(preflight) == []


def _app(mode: str, **overrides: object) -> FastAPI:
    if mode == "local":
        return build(mode="local", **overrides)
    return build_authenticated(**overrides)


def _client(app: FastAPI) -> TestClient:
    return TestClient(app, base_url=LOCAL_BASE_URL, raise_server_exceptions=False)


def _assert_unframeable(response: Response) -> None:
    assert response.headers["content-security-policy"] == "frame-ancestors 'none'"
    assert response.headers["x-frame-options"] == "DENY"


def _cors_headers(response: Response) -> list[str]:
    return [name for name in response.headers if name.startswith("access-control-")]


def _preflight(client: TestClient, origin: str) -> Response:
    return client.options(
        OPENAPI,
        headers={"origin": origin, "access-control-request-method": "PUT"},
    )


@pytest.mark.parametrize("mode", ["local", "server"])
def test_no_response_may_be_framed(mode: str) -> None:
    client = _client(_app(mode))

    for path, status in ((OPENAPI, {200}), ("/", {200, 503}), (UNKNOWN, {404})):
        response = client.get(path)
        assert response.status_code in status, path
        _assert_unframeable(response)


@pytest.mark.parametrize("mode", ["local", "server"])
def test_an_unhandled_error_may_not_be_framed(
    mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(_app(mode))
    # The SPA route fails on a missing attribute.
    monkeypatch.setattr(spa, "SPA_INDEX", None)

    response = client.get("/")

    assert response.status_code == 500
    _assert_unframeable(response)


def test_the_refusal_of_a_foreign_host_may_not_be_framed() -> None:
    response = _client(_app("local")).get("/", headers={"host": "evil.example"})

    assert response.status_code == 400
    _assert_unframeable(response)


@pytest.mark.parametrize("mode", ["local", "server"])
def test_no_other_origin_is_allowed(mode: str) -> None:
    _assert_no_cors(_client(_app(mode)))


def test_a_setting_of_blank_entries_allows_no_origin() -> None:
    # Server only: local mode refuses the setting.
    _assert_no_cors(_client(_app("server", app={"cors_origins": " , "})))


def test_a_named_origin_is_echoed_and_no_other() -> None:
    client = _client(_app("server", app={"cors_origins": f" {ORIGIN} ,"}))

    for response in (
        client.get(OPENAPI, headers={"origin": ORIGIN}),
        _preflight(client, ORIGIN),
    ):
        assert response.headers["access-control-allow-origin"] == ORIGIN
        _assert_unframeable(response)
    for response in (
        client.get(OPENAPI, headers={"origin": OTHER_ORIGIN}),
        _preflight(client, OTHER_ORIGIN),
    ):
        assert "access-control-allow-origin" not in response.headers
