"""Per route rate limiting, dependency-injected on top of the limits library.

Keyed by `user:<id>` for authenticated users, `run:<id>` for run-token callers,
otherwise by client IP.
Counters live in the storage of `app.state.rate_limiter` (Redis in server mode),
and an app without that attribute is not rate limited at all. Storage failure is
a 503 on the request, fail closed rather than open.
"""

import logging
import time
from dataclasses import dataclass
from math import ceil
from typing import cast
from uuid import UUID

import anyio.from_thread
from fastapi import Depends, Request
from limits import RateLimitItem, parse_many
from limits.aio.storage import RedisStorage, Storage
from limits.aio.strategies import SlidingWindowCounterRateLimiter
from limits.errors import StorageError
from redis.asyncio import ConnectionPool

from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.errors import TooManyRequestsError, UnavailableError
from pypsa_app.backend.models import User
from pypsa_app.backend.settings import InfraSettings, settings

logger = logging.getLogger(__name__)


def get_client_ip(request: Request) -> str:
    if settings.infra.trust_cloudflare_ip:
        cf_ip = request.headers.get("cf-connecting-ip")
        if cf_ip:
            return cf_ip
    if request.client:
        return request.client.host
    return "unknown"


def rate_limit_key(
    request: Request, user: User | None, run_id: UUID | str | None = None
) -> str:
    if user is not None:
        return f"user:{user.id}"
    if run_id is not None:
        return f"run:{run_id}"
    return f"ip:{get_client_ip(request)}"


@dataclass(frozen=True)
class RateLimiter:
    """The parsed limit tiers and the storage they are counted in."""

    storage: Storage
    strategy: SlidingWindowCounterRateLimiter
    default: list[RateLimitItem]
    login: list[RateLimitItem]
    expensive: list[RateLimitItem]
    feedback: list[RateLimitItem]
    pool: ConnectionPool | None = None
    """The connections of a Redis storage built here, None for an injected one."""

    async def aclose(self) -> None:
        """Close the pool, since `limits` gives its storages no close."""
        if self.pool is not None:
            await self.pool.aclose()


def build_rate_limiter(
    settings: InfraSettings, storage: Storage | None = None
) -> RateLimiter:
    """Parse the configured tiers; default to Redis-backed counters."""
    pool = None
    if storage is None:
        pool = ConnectionPool.from_url(cast("str", settings.redis_url))
        storage = RedisStorage(
            f"async+{settings.redis_url}",
            implementation="redispy",
            wrap_exceptions=True,
            # Documented, but missing from the type of `**options`.
            connection_pool=pool,  # ty: ignore[invalid-argument-type]
        )
    return RateLimiter(
        storage=storage,
        strategy=SlidingWindowCounterRateLimiter(storage),
        default=parse_many(settings.ratelimit_default),
        login=parse_many(settings.ratelimit_login),
        expensive=parse_many(settings.ratelimit_expensive),
        feedback=parse_many(settings.ratelimit_feedback),
        pool=pool,
    )


async def _enforce(
    request: Request,
    user: User | None,
    tier: str,
    run_id: UUID | str | None = None,
    detail: str | None = None,
) -> None:
    """Count this request against every window of the tier, 429 when one is spent.

    The tier name is an extra counter identifier, so two tiers configured with
    an identical limit string never share a bucket. Storage failure is a 503,
    fail closed like the session store on a Redis outage.
    """
    limiter: RateLimiter | None = getattr(request.app.state, "rate_limiter", None)
    if limiter is None:
        return
    key = rate_limit_key(request, user, run_id)
    items: list[RateLimitItem] = getattr(limiter, tier)
    try:
        for item in items:
            if await limiter.strategy.hit(item, tier, key):
                continue
            stats = await limiter.strategy.get_window_stats(item, tier, key)
            retry_after = max(0, ceil(stats.reset_time - time.time()))
            logger.warning(
                "Rate limit exceeded",
                extra={
                    "key": key,
                    "path": request.url.path,
                    "method": request.method,
                    "limit": str(item),
                },
            )
            raise TooManyRequestsError(retry_after, detail)
    except StorageError:
        logger.exception("Rate limit storage error")
        msg = "Rate limiting temporarily unavailable. Please try again."
        raise UnavailableError(msg) from None


async def rate_limit_default(
    request: Request, user: User | None = Depends(get_current_user_optional)
) -> None:
    await _enforce(request, user, "default")


async def rate_limit_login(
    request: Request, user: User | None = Depends(get_current_user_optional)
) -> None:
    await _enforce(request, user, "login")


async def rate_limit_expensive(
    request: Request, user: User | None = Depends(get_current_user_optional)
) -> None:
    await _enforce(request, user, "expensive")


async def rate_limit_feedback(
    request: Request, user: User | None = Depends(get_current_user_optional)
) -> None:
    # The feedback client appends the wait, as it does for the console's own 429.
    await _enforce(request, user, "feedback", detail="Too many feedback reports.")


def enforce_expensive(
    request: Request, user: User | None, run_id: UUID | str | None = None
) -> None:
    """Count one request against the expensive tier from a sync route body."""
    anyio.from_thread.run(_enforce, request, user, "expensive", run_id)
