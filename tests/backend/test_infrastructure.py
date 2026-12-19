"""The Redis client factories."""

import math

from pypsa_app.backend.infrastructure import async_redis_client, redis_client
from pypsa_app.backend.services.assistant.session_stream import SSE_WAIT

URL = "redis://localhost:6379/0"


def test_redis_client_decodes_responses() -> None:
    client = redis_client(URL)
    assert client.connection_pool.connection_kwargs["decode_responses"] is True


def test_async_redis_client_decodes_responses() -> None:
    client = async_redis_client(URL)
    assert client.connection_pool.connection_kwargs["decode_responses"] is True


def test_async_redis_client_read_timeout_is_bounded_above_the_sse_wait() -> None:
    timeout = async_redis_client(URL).connection_pool.connection_kwargs[
        "socket_timeout"
    ]
    assert timeout is not None
    assert math.isfinite(timeout)
    assert timeout > SSE_WAIT
