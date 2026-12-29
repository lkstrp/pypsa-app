"""The endpoint calls of `llm.probe`, over the in-process `fakellm_endpoint`."""

import socket
import threading
import time
from typing import Literal

import pytest

from pypsa_app.backend.services.llm import probe
from pypsa_app.backend.services.llm.probe import (
    Connection,
    _redact,
    list_endpoint_models,
    probe_model,
    refusal_text,
)
from tests.support.fakes.fakellm import MODEL_ID
from tests.support.fakes.fakellm_endpoint import FakeEndpoint

# Nothing listens on port 1, so a connection to it is refused.
UNREACHABLE_URL = "http://127.0.0.1:1/v1"


def test_list_endpoint_models_returns_the_ids_in_order(
    fakellm_endpoint: FakeEndpoint,
) -> None:
    fakellm_endpoint.models = [{"id": "a", "context_length": 8000}, {"id": "b"}]

    models, label, status = list_endpoint_models(
        Connection(fakellm_endpoint.url, "sk-a")
    )

    assert (models, label, status) == ([("a", 8000), ("b", None)], None, None)
    assert fakellm_endpoint.calls["auth"] == ["Bearer sk-a"]


def test_list_endpoint_models_on_a_401_returns_label_and_status(
    fakellm_endpoint: FakeEndpoint,
) -> None:
    fakellm_endpoint.models_status = 401
    fakellm_endpoint.models_error = "bad key"

    result = list_endpoint_models(Connection(fakellm_endpoint.url, "sk-a"))

    assert result == (None, "bad key", 401)


def test_list_endpoint_models_on_a_refused_connection_names_the_error() -> None:
    result = list_endpoint_models(Connection(UNREACHABLE_URL, None))

    assert result == (None, "ConnectError", None)


def test_probe_model_ok(fakellm_endpoint: FakeEndpoint) -> None:
    result = probe_model(Connection(fakellm_endpoint.url, "sk-a"), MODEL_ID)

    assert (result.ok, result.message, result.status) == (True, None, 200)
    assert fakellm_endpoint.calls["probes"] == [MODEL_ID]


def test_probe_model_refused_carries_the_provider_sentence(
    fakellm_endpoint: FakeEndpoint,
) -> None:
    fakellm_endpoint.probes[MODEL_ID] = '{"error": {"message": "no access"}}'
    fakellm_endpoint.probe_status = 403

    result = probe_model(Connection(fakellm_endpoint.url, "sk-a"), MODEL_ID)

    assert (result.ok, result.message, result.status) == (False, "no access", 403)


def test_probe_model_unreachable_has_no_status() -> None:
    result = probe_model(Connection(UNREACHABLE_URL, None), "m")

    assert result.ok is False
    assert result.status is None
    assert result.message == "Could not reach the endpoint: ConnectError"


def test_probe_model_refuses_an_oversized_reply(
    fakellm_endpoint: FakeEndpoint,
) -> None:
    fakellm_endpoint.probes[MODEL_ID] = "x" * (1024 * 1024 + 1)

    result = probe_model(Connection(fakellm_endpoint.url, None), MODEL_ID)

    assert (result.ok, result.message) == (False, "The reply is over 1 MiB")


@pytest.mark.parametrize("part", ["headers", "body"])
def test_probe_model_gives_up_on_a_trickled_reply(
    fakellm_endpoint: FakeEndpoint,
    part: Literal["headers", "body"],
) -> None:
    fakellm_endpoint.probe_trickle = part

    started = time.monotonic()
    result = probe_model(Connection(fakellm_endpoint.url, None), MODEL_ID, deadline=0.3)

    assert result.ok is False
    assert result.message == "Could not reach the endpoint: TimeoutError"
    # The whole trickle takes over 5s.
    assert time.monotonic() - started < 2


def test_test_connection_ok_counts_the_models(fakellm_endpoint: FakeEndpoint) -> None:
    fakellm_endpoint.models = [{"id": "a"}, {"id": "b"}]

    result = probe.test_connection(Connection(fakellm_endpoint.url, "sk-a"))

    assert (result.outcome, result.model_count) == ("ok", 2)


def test_test_connection_rejected_key_is_redacted(
    fakellm_endpoint: FakeEndpoint,
) -> None:
    fakellm_endpoint.models_status = 401
    fakellm_endpoint.models_error = "Invalid token sk-secret"

    result = probe.test_connection(Connection(fakellm_endpoint.url, "sk-secret"))

    assert result.outcome == "key_rejected"
    assert result.status_code == 401
    assert result.message == "Invalid token ***"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('{"error": {"message": " nope "}}', "nope"),
        ('{"message": "flat"}', "flat"),
        ("  plain text \n", "plain text"),
        ('{"error": {}}', '{"error": {}}'),
    ],
    ids=["nested", "flat", "plain", "no-message"],
)
def test_refusal_text_trims_the_raw_body(raw: str, expected: str) -> None:
    assert refusal_text(raw) == expected


def test_redact_hides_the_key() -> None:
    assert _redact("key sk-1 echoed", "sk-1") == "key *** echoed"
    assert _redact("key sk-1 echoed", None) == "key sk-1 echoed"
    assert _redact(None, "sk-1") is None


def test_list_endpoint_models_refuses_an_oversized_reply(
    fakellm_endpoint: FakeEndpoint,
) -> None:
    fakellm_endpoint.models = [{"id": "a", "padding": "x" * (1024 * 1024)}]

    result = list_endpoint_models(Connection(fakellm_endpoint.url, None))

    assert result == (None, "The model list reply is over 1 MiB", None)


@pytest.mark.parametrize("part", ["headers", "body"])
def test_list_endpoint_models_gives_up_on_a_trickled_reply(
    fakellm_endpoint: FakeEndpoint,
    part: Literal["headers", "body"],
) -> None:
    fakellm_endpoint.models_trickle = part

    started = time.monotonic()
    result = list_endpoint_models(Connection(fakellm_endpoint.url, None), deadline=0.3)

    assert result == (None, "TimeoutError", None)
    # The whole trickle takes over 5s.
    assert time.monotonic() - started < 2


def test_list_endpoint_models_gives_up_on_a_stalled_dns_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = threading.Event()

    def stall(*_: object, **__: object) -> None:
        release.wait(5)
        raise socket.gaierror

    monkeypatch.setenv("no_proxy", "*")  # a proxy would resolve the name instead
    monkeypatch.setattr(socket, "getaddrinfo", stall)

    started = time.monotonic()
    result = list_endpoint_models(
        Connection("http://models.test/v1", None), deadline=0.3
    )
    elapsed = time.monotonic() - started
    release.set()

    assert result == (None, "TimeoutError", None)
    assert elapsed < 2


def test_list_endpoint_models_skips_unusable_ids(
    fakellm_endpoint: FakeEndpoint,
) -> None:
    longest = "a" * 512
    fakellm_endpoint.models = [
        {"id": 7},
        {"id": ["a"]},
        {"id": {"a": "b"}},
        {"id": "b" * 513},
        {"id": ""},
        {"id": longest},
        {"id": "c"},
    ]

    models, _, _ = list_endpoint_models(Connection(fakellm_endpoint.url, None))

    assert models == [(longest, None), ("c", None)]
