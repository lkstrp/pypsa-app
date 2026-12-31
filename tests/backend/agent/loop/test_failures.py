"""The loop's SSE events: provider errors, rate limits, monitor halts and budgets."""

import json
from typing import Any
from uuid import uuid4

import pytest
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from sqlalchemy import event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from pypsa_app.backend.agent.loop import GENERIC_FAILURE, RATE_LIMITED
from pypsa_app.backend.database import get_engine
from pypsa_app.backend.schemas.agent import MessageFailure
from pypsa_app.backend.services.assistant.turn_sink import (
    Failed,
    History,
    TextDelta,
)
from pypsa_app.backend.services.assistant.turn_types import (
    ModelConfig,
)
from tests.backend.agent.loop.helpers import (
    USER_ID,
    _exec_request,
    _request,
    _stub_networks,
)
from tests.support.agent import collect_events, make_turn, of, tool_calls
from tests.support.agent_llm import patch_build_model
from tests.support.credit import OVERDRAWN, add_credit, pay_call
from tests.support.fakes.fakellm_endpoint import FakeEndpoint
from tests.support.settings import settings_override
from tests.support.statements import captured_statements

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
    assert error.message == "Request budget of 3 exhausted for this turn"
    assert events[-1] == failed


class _PaidCalls:
    """A model that writes, calls a tool and pays, then answers on its second call."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls = 0
        _stub_networks(monkeypatch)
        patch_build_model(monkeypatch, FunctionModel(stream_function=self._stream))

    async def _stream(self, messages: list, info: AgentInfo):
        self.calls += 1
        if self.calls > 1:
            yield "All done."
            return
        yield "Looking first."
        yield {0: DeltaToolCall(name="list_networks", json_args="{}")}
        pay_call(USER_ID)


def _text(events: list[Any]) -> str:
    return "".join(e.delta for e in of(events, TextDelta))


@pytest.mark.usefixtures("rows")
async def test_used_up_credit_stops_the_turn_before_its_next_call(
    engine_db: Session,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings_override(mode="server", billing={"enabled": True})
    add_credit(engine_db, USER_ID)
    model = _PaidCalls(monkeypatch)

    events = await collect_events(_exec_request())

    assert model.calls == 1
    assert _text(events) == "Looking first."
    [failed] = of(events, Failed)
    assert events[-1] == failed
    assert failed.failure == MessageFailure(
        kind="budget",
        message=f"Your balance is {OVERDRAWN}; ask an admin for credit.",
    )
    [history] = of(events, History)
    assert "Looking first." in json.dumps(history.messages)
    assert events.index(history) < events.index(failed)
    [stop] = [r for r in caplog.records if r.message == "Turn hit a request budget"]
    assert stop.budget == "Credit exhausted for this turn"


@pytest.mark.usefixtures("rows")
async def test_a_soft_limit_wallet_goes_on_below_zero(
    engine_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings_override(mode="server", billing={"enabled": True})
    add_credit(engine_db, USER_ID, hard_limit=False)
    model = _PaidCalls(monkeypatch)

    events = await collect_events(_exec_request())

    assert model.calls == 2
    assert of(events, Failed) == []
    assert _text(events).endswith("All done.")


@pytest.mark.usefixtures("rows")
async def test_with_billing_off_no_wallet_is_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings_override(mode="server", billing={"enabled": False})
    model = _PaidCalls(monkeypatch)

    with captured_statements() as statements:
        events = await collect_events(_exec_request())

    assert model.calls == 2
    assert of(events, Failed) == []
    assert statements.touching("wallets") == []


@pytest.mark.usefixtures("rows")
async def test_a_database_error_in_the_credit_check_ends_the_turn(
    engine_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings_override(mode="server", billing={"enabled": True})
    add_credit(engine_db, USER_ID, hard_limit=False)
    model = _PaidCalls(monkeypatch)

    def fail(conn, cursor, statement, parameters, context, executemany) -> None:
        if model.calls and "FROM wallets" in statement:
            raise OperationalError(statement, parameters, Exception("gone"))

    engine = get_engine()
    event.listen(engine, "before_cursor_execute", fail)
    try:
        events = await collect_events(_exec_request())
    finally:
        event.remove(engine, "before_cursor_execute", fail)

    assert model.calls == 1
    assert events[-1] == Failed(
        MessageFailure(kind="provider", message=GENERIC_FAILURE)
    )
