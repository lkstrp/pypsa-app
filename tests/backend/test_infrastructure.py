"""The Redis client factories."""

from pypsa_app.backend.infrastructure import async_redis_client, redis_client

URL = "redis://localhost:6379/0"


def test_redis_client_decodes_responses() -> None:
    client = redis_client(URL)
    assert client.connection_pool.connection_kwargs["decode_responses"] is True


def test_async_redis_client_decodes_responses() -> None:
    client = async_redis_client(URL)
    assert client.connection_pool.connection_kwargs["decode_responses"] is True
