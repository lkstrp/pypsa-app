"""The count of wrong passwords per account, which refuses further guessing."""

import logging
import time
from collections.abc import Awaitable, Callable
from math import ceil
from uuid import UUID

import anyio.from_thread
from limits import parse
from limits.aio.strategies import MovingWindowRateLimiter
from limits.errors import StorageError

from pypsa_app.backend.auth.password import verify_password
from pypsa_app.backend.errors import TooManyRequestsError, UnavailableError
from pypsa_app.backend.services.accounts.tokens import digest

logger = logging.getLogger(__name__)

WRONG_PASSWORD_LIMIT = parse("10/10minute")
RATE_LIMIT_UNAVAILABLE = "Rate limiting temporarily unavailable. Please try again."

_COUNTER = "wrong_password"
_COMBINING_DOT_ABOVE = "\u0307"


def typed_name(identifier: str) -> str:
    """Return the counted subject for a typed username or email, hashed.

    PostgreSQL can fold `İ` to a plain `i`, so Python's extra combining dot goes,
    or each `i` in a name would open a fresh count.
    """
    return f"name:{digest(identifier.casefold().replace(_COMBINING_DOT_ABOVE, ''))}"


def account(user_id: UUID) -> str:
    """Return the counted subject for a signed-in user's own password check."""
    return f"account:{user_id}"


class PasswordAttempts:
    """Checks passwords and refuses a subject with too many wrong ones.

    Without a limiter it only checks. Call it from a worker thread.
    """

    def __init__(self, limiter: MovingWindowRateLimiter | None) -> None:
        self._limiter = limiter

    def verify(self, subject: str, password: str, password_hash: str) -> bool:
        """Return whether the password matches, 429 once the subject's count is spent.

        The count is read again after the check: parallel requests all pass the
        first look, and only those within the limit may learn the outcome.
        """
        limiter = self._limiter
        if limiter is None:
            return verify_password(password, password_hash)

        anyio.from_thread.run(self._refuse_unless, limiter, limiter.test, subject)
        matches = verify_password(password, password_hash)
        anyio.from_thread.run(
            self._refuse_unless,
            limiter,
            limiter.test if matches else limiter.hit,
            subject,
        )
        return matches

    async def _refuse_unless(
        self,
        limiter: MovingWindowRateLimiter,
        within_limit: Callable[..., Awaitable[bool]],
        subject: str,
    ) -> None:
        """Raise 429 unless the limiter's `test` or `hit` finds the count unspent."""
        try:
            if await within_limit(WRONG_PASSWORD_LIMIT, _COUNTER, subject):
                return
            stats = await limiter.get_window_stats(
                WRONG_PASSWORD_LIMIT, _COUNTER, subject
            )
        except StorageError:
            logger.exception("Rate limit storage error")
            raise UnavailableError(RATE_LIMIT_UNAVAILABLE) from None
        retry_after = max(1, ceil(stats.reset_time - time.time()))
        logger.warning("Too many wrong passwords", extra={"key": subject})
        raise TooManyRequestsError(
            retry_after,
            f"Too many wrong passwords. Try again in {retry_after} seconds.",
        )
