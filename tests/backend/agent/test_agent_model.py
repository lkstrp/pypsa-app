"""Model construction from per-turn config."""

import asyncio

import httpx
import pytest

from pypsa_app.backend.agent import model as agent_model
from pypsa_app.backend.agent.model import LLM_REQUEST_TIMEOUT, build_model
from pypsa_app.backend.schemas.turn import ModelConfig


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
