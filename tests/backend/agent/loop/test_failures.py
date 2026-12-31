"""The loop's SSE events: provider errors, rate limits, monitor halts and budgets."""

import json
from uuid import uuid4

import pytest
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from pypsa_app.backend.agent.loop import GENERIC_FAILURE, RATE_LIMITED
from pypsa_app.backend.schemas.agent import MessageFailure
from pypsa_app.backend.services.assistant.turn_sink import (
    Failed,
    History,
)
from pypsa_app.backend.services.assistant.turn_types import (
    ModelConfig,
)
from tests.backend.agent.loop.helpers import (
    _exec_request,
    _request,
    _stub_networks,
)
from tests.support.agent import collect_events, make_turn, of, tool_calls
from tests.support.agent_llm import patch_build_model
from tests.support.fakes.fakellm_endpoint import FakeEndpoint
from tests.support.settings import settings_override

_DETAIL = (
    "Invalid schema for function 'settle_spec': In context=('properties', "
    "'value'), schema must have a 'type' key."
)


def _http(status: int, body: object) -> ModelHTTPError:
    return ModelHTTPError(status_code=status, model_name="llama3", body=body)


@pytest.mark.parametrize(
    ("error", "status", "message"),
    [
        pytest.param(
            RuntimeError("connection reset"), None, GENERIC_FAILURE, id="non-http"
        ),
        pytest.param(
            _http(401, {"error": "bad key"}),
            401,
            "The model provider refused the request (HTTP 401).",
            id="refused-without-a-message",
        ),
        pytest.param(
            _http(429, {"error": {"message": "cooldown"}}),
            429,
            RATE_LIMITED,
            id="rate-limited",
        ),
        pytest.param(
            _http(400, {"message": "model not allowed"}),
            400,
            "model not allowed",
            id="message-at-top-level",
        ),
        pytest.param(
            _http(400, {"error": {"message": "model not allowed"}}),
            400,
            "model not allowed",
            id="message-under-error",
        ),
        pytest.param(
            _http(400, {"error": {"message": "x" * 900}}),
            400,
            "x" * 500,
            id="long-message-cut-to-500",
        ),
        pytest.param(
            _http(
                400,
                {"error": {"message": "ChatGPT API error: 400", "detail": _DETAIL}},
            ),
            400,
            f"ChatGPT API error: 400: {_DETAIL}",
            id="detail-follows-the-message",
        ),
        pytest.param(
            _http(400, {"detail": "bad tool schema"}),
            400,
            "bad tool schema",
            id="detail-alone",
        ),
    ],
)
async def test_a_provider_failure_ends_the_turn_with_its_error_event(
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    status: int | None,
    message: str,
) -> None:
    async def stream_refused(messages, info: AgentInfo):
        raise error
        yield ""  # pragma: no cover - unreachable, keeps this an async generator

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_refused))
    events = await collect_events(_request())

    failure = of(events, Failed)[0].failure
    assert events[-1] == Failed(failure)
    assert failure.kind == "provider"
    assert failure.status == status
    assert failure.message == message


async def test_unreachable_endpoint_becomes_error_event() -> None:
    request = make_turn(
        # Port 9 is unassigned locally, so the connection fails fast.
        model=ModelConfig(model="llama3", base_url="http://127.0.0.1:9/v1"),
    )
    events = await collect_events(request)
    assert isinstance(events[-1], Failed)
    assert events[-1].failure.message == GENERIC_FAILURE


@pytest.mark.parametrize("in_stream", [False, True], ids=["refused", "in-stream"])
async def test_a_provider_that_echoes_the_key_reaches_neither_reply_nor_log(
    fakellm_endpoint: FakeEndpoint, caplog: pytest.LogCaptureFixture, *, in_stream: bool
) -> None:
    key = uuid4().hex
    said = f"Bad key {key}"
    if in_stream:
        fakellm_endpoint.stream_error = said
    else:
        fakellm_endpoint.probe_status = 401
        fakellm_endpoint.probes["llama3"] = json.dumps({"error": {"message": said}})
    config = ModelConfig(model="llama3", api_key=key, base_url=fakellm_endpoint.url)

    events = await collect_events(make_turn(model=config))

    [failed] = of(events, Failed)
    assert key not in failed.failure.message
    if not in_stream:
        assert failed.failure.message == "Bad key ***"
    assert "Turn failed" in caplog.text
    assert "Bad key ***" in caplog.text
    assert key not in caplog.text


@pytest.mark.usefixtures("rows")
async def test_tool_call_budget_exhausted_yields_budget_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A model that keeps calling a tool forever hits the per-turn budget
    instead of looping past it, and the stream reports why."""
    _stub_networks(monkeypatch)
    settings_override(agent={"tool_call_budget": 5})

    async def stream_model(messages, info: AgentInfo):
        yield {0: DeltaToolCall(name="list_networks", json_args="{}")}

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_exec_request())

    assert len(tool_calls(events)) == 5
    error = of(events, Failed)[0]
    assert error == Failed(
        MessageFailure(
            kind="budget", message="Tool-call budget of 5 exhausted for this turn"
        )
    )
    assert events[-1] == error
    # Tool calls made before the budget ran out must still land in history and usage.
    [history] = of(events, History)
    assert history.messages
    assert events.index(history) < events.index(error)


@pytest.mark.usefixtures("rows")
async def test_tree_request_budget_exhausted_yields_budget_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A model that keeps requesting past the tree budget ends the turn with a
    `budget` error naming the request budget, after usage."""
    monkeypatch.setattr("pypsa_app.backend.agent.deps.TREE_REQUEST_BUDGET", 3)
    _stub_networks(monkeypatch)

    async def stream_model(messages, info: AgentInfo):
        yield {0: DeltaToolCall(name="list_networks", json_args="{}")}

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_exec_request())

    failed = of(events, Failed)[0]
    error = failed.failure
    assert events.index(of(events, History)[0]) < events.index(failed)
    assert error.kind == "budget"
    assert "Request budget of 3" in error.message
    assert events[-1] == failed
