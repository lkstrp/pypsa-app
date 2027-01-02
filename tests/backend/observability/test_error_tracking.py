"""init_error_tracking and the events the SDK sends for a failing request."""

import builtins
import json
import sys
import uuid
from collections.abc import Iterator

import pytest
import sentry_sdk
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sentry_sdk.envelope import Envelope
from sentry_sdk.transport import Transport

from pypsa_app.backend.api.error_handlers import install_exception_handlers
from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.extras import MissingServerPackageError
from pypsa_app.backend.observability.correlation import (
    REQUEST_ID_HEADER,
    RequestIdMiddleware,
    current_context,
    request_id_var,
)
from pypsa_app.backend.observability.tracking import init_error_tracking
from pypsa_app.backend.settings import Settings
from pypsa_app.worker.scope import job_scope
from tests.support.settings import BUCKET_SETTINGS, merged, settings_override

POSTGRES_URL = "postgresql+psycopg2://u:p@localhost:5432/db"
REDIS_URL = "redis://localhost:6379/0"


def server_settings(**overrides: object) -> Settings:
    return Settings(
        **merged(
            {
                "mode": "server",
                "infra": {"database_url": POSTGRES_URL, "redis_url": REDIS_URL},
            },
            BUCKET_SETTINGS,
            overrides,
        )
    )


def test_returns_false_and_never_imports_the_sdk_when_dsn_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_import = builtins.__import__

    def guard(name: str, *args: object, **kwargs: object) -> object:
        if name == "sentry_sdk" or name.startswith("sentry_sdk."):
            msg = "sentry_sdk imported with PYPSA_APP_INFRA_SENTRY_DSN unset"
            raise AssertionError(msg)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guard)

    assert init_error_tracking(Settings()) is False


def test_a_dsn_without_the_sdk_names_the_setting_the_package_and_the_extra(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "sentry_sdk", None)
    settings = server_settings(infra={"sentry_dsn": "https://key@example.com/1"})

    with pytest.raises(MissingServerPackageError) as refused:
        init_error_tracking(settings)

    message = str(refused.value)
    assert "PYPSA_APP_INFRA_SENTRY_DSN" in message
    assert "sentry-sdk" in message
    assert "uv sync --extra server" in message


def test_a_dsn_initialises_the_sdk_with_environment_release_and_pii_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: dict[str, object] = {}
    monkeypatch.setattr("sentry_sdk.init", lambda **kwargs: calls.update(kwargs))
    settings = server_settings(
        infra={
            "sentry_dsn": "https://key@example.com/1",
            "sentry_environment": "staging",
        }
    )

    assert init_error_tracking(settings) is True
    assert calls["dsn"] == "https://key@example.com/1"
    assert calls["environment"] == "staging"
    assert calls["send_default_pii"] is False
    assert calls["traces_sample_rate"] == 0.0
    assert "release" in calls


def test_before_send_tags_the_event_with_the_current_request_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: dict[str, object] = {}
    monkeypatch.setattr("sentry_sdk.init", lambda **kwargs: calls.update(kwargs))
    settings = server_settings(infra={"sentry_dsn": "https://key@example.com/1"})
    init_error_tracking(settings)

    before_send = calls["before_send"]
    token = request_id_var.set("req-abc")
    try:
        event = before_send({}, {})
    finally:
        request_id_var.reset(token)

    assert event["tags"]["request_id"] == "req-abc"


class RecordingTransport(Transport):
    """Keeps the events the SDK would have sent."""

    def __init__(self) -> None:
        super().__init__()
        self.events: list[dict] = []

    def capture_envelope(self, envelope: Envelope) -> None:
        event = envelope.get_event()
        if event is not None:
            self.events.append(event)


@pytest.fixture
def sentry(monkeypatch: pytest.MonkeyPatch) -> Iterator[RecordingTransport]:
    """The real SDK, set up by init_error_tracking, sending nowhere."""
    transport = RecordingTransport()
    real_init = sentry_sdk.init
    monkeypatch.setattr(
        "sentry_sdk.init",
        lambda **kwargs: real_init(transport=transport, **kwargs),
    )
    init_error_tracking(
        server_settings(infra={"sentry_dsn": "https://key@example.com/1"})
    )
    yield transport
    sentry_sdk.get_client().close()
    sentry_sdk.get_global_scope().set_client(None)


def failing_app() -> FastAPI:
    """Built after the SDK is set up, which patches route creation."""
    app = FastAPI()
    app.add_middleware(RequestIdMiddleware)
    install_exception_handlers(app)

    @app.post("/oops")
    def _oops(body: dict[str, str]) -> None:
        msg = "boom"
        raise RuntimeError(msg)

    @app.get("/domain-oops")
    def _domain_oops() -> None:
        msg = "nope"
        raise UnprocessableError(msg)

    return app


def test_an_unexpected_error_sends_one_event_without_locals_or_body(
    sentry: RecordingTransport,
) -> None:
    password = uuid.uuid4().hex
    client = TestClient(failing_app(), raise_server_exceptions=False)

    response = client.post("/oops", json={"note": password})

    assert response.status_code == 500
    [event] = sentry.events
    assert event["tags"]["request_id"] == response.headers[REQUEST_ID_HEADER]
    frames = [
        frame
        for value in event["exception"]["values"]
        for frame in value["stacktrace"]["frames"]
    ]
    assert frames
    assert not any("vars" in frame for frame in frames)
    assert password not in json.dumps(event, default=str)


def test_a_domain_error_sends_no_event(sentry: RecordingTransport) -> None:
    client = TestClient(failing_app(), raise_server_exceptions=False)

    assert client.get("/domain-oops").status_code == 422
    assert sentry.events == []


def test_job_scope_binds_ids_and_initialises_sentry_in_a_flow_subprocess(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.setattr("sentry_sdk.init", lambda **kwargs: calls.append(kwargs))
    settings_override(
        mode="server",
        infra={
            "database_url": POSTGRES_URL,
            "redis_url": REDIS_URL,
            "sentry_dsn": "https://key@example.com/1",
        },
    )
    run_id = uuid.uuid4()

    with job_scope(run_id=run_id):
        assert current_context()["run_id"] == str(run_id)
    assert "run_id" not in current_context()
    assert [call["dsn"] for call in calls] == ["https://key@example.com/1"]
