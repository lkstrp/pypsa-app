"""Model construction from per-turn config."""

import asyncio
import json
import traceback
from uuid import uuid4

import httpx
import openai
import pytest
from pydantic_ai.exceptions import ModelAPIError, ModelHTTPError
from pydantic_ai.messages import ModelRequest, UserPromptPart
from pydantic_ai.models import ModelRequestParameters
from sqlalchemy.orm import Session

from pypsa_app.backend.agent import model as agent_model
from pypsa_app.backend.agent.model import LLM_REQUEST_TIMEOUT, build_model
from pypsa_app.backend.services.assistant.turn_types import ModelConfig
from pypsa_app.backend.services.metering.entries import usage_context
from tests.support.agent import make_turn
from tests.support.fakes.fakellm_endpoint import FakeEndpoint
from tests.support.metering import MeteredTurn


@pytest.mark.parametrize(
    ("config", "name"),
    [
        pytest.param(
            ModelConfig(model="llama3", base_url="http://localhost:11434/v1"),
            "llama3",
            id="base-url",
        ),
        pytest.param(
            ModelConfig(
                model="claude-sonnet-4-5", base_url="https://api.anthropic.com/v1/"
            ),
            "claude-sonnet-4-5",
            id="no-api-key",
        ),
    ],
)
async def test_a_model_is_built_from_its_config(config: ModelConfig, name: str) -> None:
    assert build_model(config).model_name == name


def test_the_request_timeout_bounds_a_stalled_provider() -> None:
    assert LLM_REQUEST_TIMEOUT == httpx.Timeout(
        connect=10.0, read=180.0, write=30.0, pool=10.0
    )


async def test_models_share_one_client_per_event_loop_carrying_the_timeout() -> None:
    config = ModelConfig(model="llama3", base_url="http://localhost:11434/v1")

    first = build_model(config).client
    second = build_model(config).client

    client = agent_model._http_client()
    assert client.timeout == LLM_REQUEST_TIMEOUT
    assert first._client is client
    assert second._client is client


async def test_a_new_event_loop_gets_its_own_client() -> None:
    here = agent_model._http_client()

    there = await asyncio.to_thread(lambda: asyncio.run(_client_of_a_fresh_loop()))

    assert there is not here


async def _client_of_a_fresh_loop() -> httpx.AsyncClient:
    return agent_model._http_client()


async def _ask(config: ModelConfig, *, stream: bool) -> None:
    model = build_model(config)
    messages = [ModelRequest(parts=[UserPromptPart(content="hi")])]
    if not stream:
        await model.request(messages, None, ModelRequestParameters())
        return
    async with model.request_stream(messages, None, ModelRequestParameters()) as reply:
        async for _ in reply:
            pass


def _keyed_config(endpoint: FakeEndpoint, key: str) -> ModelConfig:
    return ModelConfig(model="llama3", api_key=key, base_url=endpoint.url)


@pytest.mark.parametrize("stream", [False, True], ids=["plain", "streaming"])
async def test_a_refusal_that_echoes_the_key_is_masked(
    fakellm_endpoint: FakeEndpoint, *, stream: bool
) -> None:
    key = uuid4().hex
    fakellm_endpoint.probe_status = 401
    fakellm_endpoint.probes["llama3"] = json.dumps(
        {"error": {"message": f"Bad key {key}", "seen": [{key: f"Bearer {key}"}]}}
    )

    with pytest.raises(ModelHTTPError) as caught:
        await _ask(_keyed_config(fakellm_endpoint, key), stream=stream)

    error = caught.value
    assert error.status_code == 401
    assert error.headers
    assert error.body == {"message": "Bad key ***", "seen": [{"***": "Bearer ***"}]}
    assert key not in str(error)
    assert key not in "".join(traceback.format_exception(error))


async def test_an_error_read_from_the_stream_is_masked(
    fakellm_endpoint: FakeEndpoint,
) -> None:
    key = uuid4().hex
    fakellm_endpoint.stream_error = f"Key {key} has no quota"

    with pytest.raises(ModelAPIError) as caught:
        await _ask(_keyed_config(fakellm_endpoint, key), stream=True)

    assert caught.value.message == "Key *** has no quota"
    assert key not in "".join(traceback.format_exception(caught.value))


@pytest.mark.parametrize("stream", [False, True], ids=["plain", "streaming"])
async def test_an_error_without_the_key_is_the_original_one(
    fakellm_endpoint: FakeEndpoint, *, stream: bool
) -> None:
    fakellm_endpoint.probe_status = 401
    fakellm_endpoint.probes["llama3"] = json.dumps({"error": {"message": "no"}})

    with pytest.raises(ModelHTTPError) as caught:
        await _ask(_keyed_config(fakellm_endpoint, uuid4().hex), stream=stream)

    assert isinstance(caught.value.__cause__, openai.APIStatusError)


async def test_a_streamed_answer_of_a_built_model_is_booked_on_its_turn(
    fakellm_endpoint: FakeEndpoint, engine_db: Session
) -> None:
    turn = MeteredTurn(engine_db)

    with usage_context(turn.ctx):
        await _ask(_keyed_config(fakellm_endpoint, "sk-test"), stream=True)

    (row,) = turn.rows()
    assert (row.source_kind, row.source_id) == ("message", str(turn.message.id))
    assert "estimated" not in row.detail
    # The usage every reply of the fake server reports.
    assert turn.columns() == (10, 2, 0, 0)
    assert (row.detail["input_tokens"], row.detail["output_tokens"]) == (10, 2)


def test_the_repr_of_a_config_and_of_a_turn_lacks_the_key() -> None:
    key = uuid4().hex
    config = ModelConfig(model="llama3", api_key=key, base_url="http://llm")

    for held in (config, make_turn(model=config)):
        assert key not in repr(held)
        assert key not in str(held)
