"""Correlation id contextvars, the request-id middleware, and their reach
into the catch-all error handler.
"""

import logging
import uuid
from pathlib import Path

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient

from pypsa_app.backend.observability.correlation import (
    REQUEST_ID_HEADER,
    bound,
    current_context,
)
from pypsa_app.backend.observability.logging import ContextFilter, TextFormatter
from tests.support.app import LOCAL_BASE_URL, VERSION_PATH, build
from tests.support.schema import install_schema
from tests.support.settings import settings_override

_ACCESS_LOGGER = "pypsa_app.backend.observability.correlation"


@pytest.fixture(autouse=True)
def _isolated_database(tmp_path: Path) -> None:
    """The version route reads the DB. A private, migrated sqlite file, so
    the test doesn't depend on whatever the real data directory holds."""
    settings_override(app={"data_dir": str(tmp_path)})
    install_schema()


def _access_records(
    caplog: pytest.LogCaptureFixture,
) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == _ACCESS_LOGGER]


def _client_with_boom() -> TestClient:
    """The wired app plus one route that always raises, for the 500 path."""
    app = build()
    router = APIRouter()

    @router.get("/__boom")
    def _boom() -> None:
        msg = "boom"
        raise RuntimeError(msg)

    app.include_router(router)
    # build() registers the SPA catch-all last whenever a frontend build is
    # present (as in CI); it would serve index.html for /__boom and mask the
    # 500 path. Move the just-added route ahead of it.
    app.router.routes.insert(0, app.router.routes.pop())
    return TestClient(app, base_url=LOCAL_BASE_URL, raise_server_exceptions=False)


def test_every_response_carries_a_request_id(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A printable one of up to 128 characters is echoed, any other is minted."""
    caplog.set_level(logging.INFO)
    client = TestClient(build(), base_url=LOCAL_BASE_URL)

    def request_id(**headers: str) -> str:
        return client.get("/health", headers=headers).headers[REQUEST_ID_HEADER]

    assert request_id(**{REQUEST_ID_HEADER: "my-trace-id-123"}) == "my-trace-id-123"
    minted = [
        request_id(),
        request_id(**{REQUEST_ID_HEADER: "x" * 129}),
        request_id(**{REQUEST_ID_HEADER: "\x01bad"}),
    ]
    assert len(set(minted)) == 3
    for value in minted:
        assert uuid.UUID(hex=value).hex == value
    # `/health` is polled, so it leaves no access line.
    assert _access_records(caplog) == []


def test_bound_sets_run_id_and_clears_it_after() -> None:
    assert "run_id" not in current_context()

    with bound(run_id=uuid.uuid4()):
        assert "run_id" in current_context()

    assert "run_id" not in current_context()


def test_the_catchall_500_body_includes_the_request_id(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The handler logs with the request id, so no access line follows."""
    caplog.set_level(logging.INFO)

    response = _client_with_boom().get("/__boom")

    assert response.status_code == 500
    body = response.json()
    assert body["detail"] == "An internal server error occurred"
    assert body["request_id"] == response.headers[REQUEST_ID_HEADER]
    assert _access_records(caplog) == []


def test_a_request_emits_one_access_log_line_carrying_the_request_id(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    # conftest stubs configure_logging, so attach its filter to caplog's handler.
    caplog.handler.addFilter(ContextFilter())

    TestClient(build(), base_url=LOCAL_BASE_URL).get(
        VERSION_PATH, headers={REQUEST_ID_HEADER: "acceptance-1"}
    )

    records = _access_records(caplog)
    assert len(records) == 1
    record = records[0]
    assert record.method == "GET"
    assert record.path == VERSION_PATH
    assert record.status == 200
    assert record.request_id == "acceptance-1"


def test_a_path_with_control_bytes_gives_one_line_in_text_format(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)

    TestClient(build(), base_url=LOCAL_BASE_URL).get(
        "/api/v1/x%0aFORGED%1b[31m", headers={"Accept": "application/json"}
    )

    [record] = _access_records(caplog)
    assert record.path == "/api/v1/x\nFORGED\x1b[31m"
    # conftest stubs configure_logging, so the record is formatted here.
    line = TextFormatter("%(message)s").format(record)
    assert r"/api/v1/x\nFORGED\x1b[31m" in line
    assert line.isprintable()
