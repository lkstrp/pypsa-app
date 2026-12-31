"""The Redis client factories and the address the logs name."""

import logging
import math
from collections.abc import Callable
from typing import Any

import pytest

from pypsa_app.backend.auth.session import SessionStore
from pypsa_app.backend.cache import CacheService
from pypsa_app.backend.infrastructure import (
    async_redis_client,
    redis_client,
)
from pypsa_app.backend.services.assistant.session_stream import SSE_WAIT
from tests.support.settings import settings_override

URL = "redis://localhost:6379/0"


@pytest.mark.parametrize("factory", [redis_client, async_redis_client])
def test_redis_clients_decode_responses(factory: Callable[[str], Any]) -> None:
    client = factory(URL)
    assert client.connection_pool.connection_kwargs["decode_responses"] is True


def test_async_redis_client_read_timeout_is_bounded_above_the_sse_wait() -> None:
    timeout = async_redis_client(URL).connection_pool.connection_kwargs[
        "socket_timeout"
    ]
    assert timeout is not None
    assert math.isfinite(timeout)
    assert timeout > SSE_WAIT


@pytest.mark.parametrize("client", [SessionStore, CacheService])
def test_redis_consumers_log_no_password(
    client: Callable[[], Any], caplog: pytest.LogCaptureFixture
) -> None:
    settings_override(
        mode="server",
        infra={
            "database_url": "postgresql://x/y",
            "redis_url": "redis://:hunter2@redis:6379/0",
        },
    )

    with caplog.at_level(logging.INFO):
        client()

    logged = [str(vars(record)) for record in caplog.records]
    assert any("redis://:***@redis:6379/0" in line for line in logged)
    assert not any("hunter2" in line for line in logged)
