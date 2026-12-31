"""The wrong-password count under parallel guessing."""

import asyncio
from collections import Counter

import anyio.to_thread
from limits.aio.storage import MemoryStorage
from limits.aio.strategies import MovingWindowRateLimiter

from pypsa_app.backend.auth.password import hash_password
from pypsa_app.backend.errors import TooManyRequestsError
from pypsa_app.backend.services.accounts.password_attempts import (
    PasswordAttempts,
    typed_name,
)


async def test_parallel_wrong_tries_get_ten_answers() -> None:
    attempts = PasswordAttempts(MovingWindowRateLimiter(MemoryStorage()))
    password_hash = hash_password("right")

    def _try() -> str:
        try:
            matches = attempts.verify(typed_name("alice"), "wrong", password_hash)
        except TooManyRequestsError:
            return "refused"
        return "right" if matches else "wrong"

    outcomes = await asyncio.gather(
        *(anyio.to_thread.run_sync(_try) for _ in range(30))
    )

    assert Counter(outcomes) == {"wrong": 10, "refused": 20}
