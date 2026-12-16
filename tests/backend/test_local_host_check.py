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


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", CONNECTION_TEST),
        ("PUT", INSTANCE_WRITE),
        ("GET", "/"),
        ("GET", OPENAPI),
    ],
)
def test_foreign_host_is_refused_in_local_mode(method: str, path: str) -> None:
    client = TestClient(build(mode="local"))
    response = client.request(
        method, path, headers={"host": FOREIGN}, json={"base_url": "http://x"}
    )
    assert response.status_code == 400
    assert response.text == "Invalid host header"


@pytest.mark.parametrize(
    "host",
    ["localhost:8000", "127.0.0.1:8000", "[::1]:8000", "LOCALHOST:8000", "localhost"],
)
def test_loopback_hosts_pass_in_local_mode(host: str) -> None:
    client = TestClient(build(mode="local"))
    assert _status(client, host) == 200


def test_missing_host_is_refused() -> None:
    client = TestClient(build(mode="local"))
    response = client.get(OPENAPI, headers={"host": ""})
    assert response.status_code == 400


def test_explicit_bind_host_passes() -> None:
    client = TestClient(
        build(
            mode="local",
            app={"bind_host": "192.168.1.5"},
            store={"file_host_url": "http://192.168.1.5:8001"},
        )
    )
    assert _status(client, "192.168.1.5:8000") == 200
    assert _status(client, FOREIGN) == 400


def test_explicit_ipv6_bind_host_passes_bracketed() -> None:
    client = TestClient(
        build(
            mode="local",
            app={"bind_host": "fe80::1"},
            store={"file_host_url": "http://[fe80::1]:8001"},
        )
    )
    assert _status(client, "[fe80::1]:8000") == 200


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
