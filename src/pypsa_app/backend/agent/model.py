"""Build a PydanticAI model from the per-turn config.

It speaks the OpenAI chat completions protocol.
"""

import asyncio
import traceback
import weakref
from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager, contextmanager
from typing import Any

import httpx
from openai.types.chat import ChatCompletionChunk
from pydantic_ai import RunContext
from pydantic_ai.exceptions import ModelAPIError, ModelHTTPError
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import ModelRequestParameters, StreamedResponse
from pydantic_ai.models.openai import (
    OpenAIChatModel,
    OpenAIStreamedResponse,
)
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import RequestUsage

from pypsa_app.backend.services.assistant.turn_types import ModelConfig
from pypsa_app.backend.services.metering.llm import MeteredModel, mark_answered
from pypsa_app.redaction import mask_key

# The read bound is the longest silence between streamed chunks.
LLM_REQUEST_TIMEOUT = httpx.Timeout(connect=10.0, read=180.0, write=30.0, pool=10.0)

# One client per event loop, so a gone loop never leaves a pooled connection behind.
_clients: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient] = (
    weakref.WeakKeyDictionary()
)


def _http_client() -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    client = _clients.get(loop)
    if client is None:
        client = _clients[loop] = httpx.AsyncClient(
            timeout=LLM_REQUEST_TIMEOUT,
            # An explicit transport keeps httpx from reading the proxy variables.
            transport=httpx.AsyncHTTPTransport(),
        )
    return client


def _masked(value: object, key: str) -> object:
    """Return a JSON error body with ``key`` masked in every string."""
    if isinstance(value, str):
        return mask_key(value, key)
    if isinstance(value, dict):
        return {_masked(k, key): _masked(v, key) for k, v in value.items()}
    if isinstance(value, list):
        return [_masked(item, key) for item in value]
    return value


@contextmanager
def _key_masked(key: str | None) -> Generator[None]:
    """Replace a provider error that carries ``key`` with a masked copy."""
    try:
        yield
    except ModelAPIError as e:
        if not key or key not in "".join(traceback.format_exception(e)):
            raise
        # No cause on the copy, the SDK error underneath holds the reply too.
        if not isinstance(e, ModelHTTPError):
            raise ModelAPIError(e.model_name, mask_key(e.message, key)) from None
        raise ModelHTTPError(
            e.status_code,
            e.model_name,
            _masked(e.body, key),
            headers=e.headers,
            suggested_model_id=e.suggested_model_id,
        ) from None


class _LastUsageStream(OpenAIStreamedResponse):
    """A stream whose last usage report wins.

    The library adds reports up, but some providers send running totals.
    """

    def _map_usage(self, response: ChatCompletionChunk) -> RequestUsage:
        if response.usage is not None:
            self._usage = RequestUsage()
        return super()._map_usage(response)


class _KeyMaskingModel(OpenAIChatModel):
    """An `OpenAIChatModel` whose errors never carry the key it sends.

    It also tells the meter when the provider answers a call.
    """

    def __init__(
        self, model_name: str, *, provider: OpenAIProvider, api_key: str | None
    ) -> None:
        super().__init__(model_name, provider=provider)
        self._api_key = api_key

    @property
    def _streamed_response_cls(self) -> type[OpenAIStreamedResponse]:
        return _LastUsageStream

    async def _completions_create(self, *args: Any, **kwargs: Any) -> Any:
        # Returns once the provider has answered, before a stream's first chunk is read.
        try:
            response = await super()._completions_create(*args, **kwargs)
        except ModelAPIError as e:
            # The cause of an answer that is not valid JSON or UTF-8.
            if isinstance(e.__cause__, ValueError):
                mark_answered()
            raise
        mark_answered()
        return response

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        with _key_masked(self._api_key):
            return await super().request(
                messages, model_settings, model_request_parameters
            )

    @asynccontextmanager
    async def request_stream(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
        run_context: RunContext[Any] | None = None,
    ) -> AsyncGenerator[StreamedResponse]:
        # An error from reading the stream is thrown in here at the yield.
        with _key_masked(self._api_key):
            async with super().request_stream(
                messages, model_settings, model_request_parameters, run_context
            ) as response:
                yield response


def build_model(config: ModelConfig) -> MeteredModel:
    provider = OpenAIProvider(
        api_key=config.api_key or "unused",
        base_url=config.base_url,
        http_client=_http_client(),
    )
    return MeteredModel(
        _KeyMaskingModel(config.model, provider=provider, api_key=config.api_key)
    )
