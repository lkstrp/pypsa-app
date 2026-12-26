"""Local mode refuses requests addressed to a foreign host (DNS rebinding)."""

import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.settings import API_V1_PREFIX
from tests.support.app import build, build_authenticated

FOREIGN = "evil.example:8000"
CONNECTION_TEST = f"{API_V1_PREFIX}/settings/agent-llm/test"
# Needs no database, so a pass shows only the Host check.
OPENAPI = f"{API_V1_PREFIX}/openapi.json"
INSTANCE_WRITE = f"{API_V1_PREFIX}/settings/instance/agent_enabled"


def _status(
    client: TestClient, host: str, method: str = "GET", path: str = OPENAPI
) -> int:
    return client.request(method, path, headers={"host": host}, json={}).status_code


def test_local_mode_answers_loopback_names_only() -> None:
    client = TestClient(build(mode="local"))

    for host in (
        "localhost:8000",
        "127.0.0.1:8000",
        "[::1]:8000",
        "LOCALHOST:8000",
        "localhost",
    ):
        assert _status(client, host) == 200, host
    assert _status(client, "") == 400
    for method, path in (
        ("POST", CONNECTION_TEST),
        ("PUT", INSTANCE_WRITE),
        ("GET", "/"),
        ("GET", OPENAPI),
    ):
        response = client.request(
            method, path, headers={"host": FOREIGN}, json={"base_url": "http://x"}
        )
        assert response.status_code == 400, path
        assert response.text == "Invalid host header"


@pytest.mark.parametrize(
    ("bind", "file_host_url", "host"),
    [
        ("192.168.1.5", "http://192.168.1.5:8001", "192.168.1.5:8000"),
        ("fe80::1", "http://[fe80::1]:8001", "[fe80::1]:8000"),
    ],
    ids=["ipv4", "ipv6-bracketed"],
)
def test_explicit_bind_host_passes(bind: str, file_host_url: str, host: str) -> None:
    client = TestClient(
        build(
            mode="local",
            app={"bind_host": bind},
            store={"file_host_url": file_host_url},
        )
    )
    assert _status(client, host) == 200
    assert _status(client, FOREIGN) == 400


@pytest.mark.parametrize("bind", ["0.0.0.0", "::"])
def test_wildcard_bind_adds_no_names(bind: str) -> None:
    client = TestClient(
        build(
            mode="local",
            app={"bind_host": bind},
            store={"file_host_url": "http://files.example:8001"},
        )
    )
    assert _status(client, f"{bind}:8000") == 400
    assert _status(client, f"[{bind}]:8000") == 400
    assert _status(client, "localhost:8000") == 200


def test_server_mode_accepts_any_host() -> None:
    client = TestClient(build_authenticated())
    assert _status(client, FOREIGN) == 200
