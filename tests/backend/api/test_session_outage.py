"""A session store outage is a 503, not a 500 and not a silent sign-out.

This was broken for the least visible reason: the handler caught the builtin
ConnectionError, and redis-py raises its own unrelated class of the same name.
The first test fails against the builtin spelling, which is the point of it.
"""

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from pypsa_app.backend.auth import authenticate
from pypsa_app.backend.auth import session as session_module
from pypsa_app.backend.errors import UnavailableError
from tests.support.settings import settings_override


class BrokenStore:
    def __init__(self, exc: Exception) -> None:
        self.exc = exc

    def get_user_id(self, session_id: str) -> None:
        raise self.exc


@pytest.mark.parametrize(
    "exc",
    [
        RedisConnectionError("connection refused"),
        RedisTimeoutError("timed out"),
        OSError("socket died"),
    ],
    ids=["redis-connection-error", "redis-timeout", "os-error"],
)
def test_store_outage_is_503(exc: Exception) -> None:
    settings_override(mode="server")
    session_module.store.install(BrokenStore(exc))

    with pytest.raises(UnavailableError) as raised:
        authenticate.resolve_current_user(None, "some-session-id")

    assert raised.value.status_code == 503
