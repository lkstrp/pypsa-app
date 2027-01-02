"""Per route rate limiting, dependency-injected on top of the limits library.

Keyed by `user:<id>` for authenticated users, `run:<id>` for run-token callers,
otherwise by client IP, an IPv6 one by its /64 network. The login tier always
counts by client IP, so a session brings no new tries. On the store tier a
request with an `Authorization` header counts by its run or else by client IP,
never by user.
Counters live in the storage of `app.state.rate_limiter` (Redis in server mode),
and an app without that attribute is not rate limited at all. Storage failure is
a 503 on the request, fail closed rather than open.
"""

import logging
import time
from dataclasses import dataclass
from ipaddress import IPv6Address, IPv6Network, ip_address
from math import ceil
from typing import cast
from uuid import UUID

import anyio.from_thread
from fastapi import Depends, Request
from limits import RateLimitItem, parse_many
from limits.aio.storage import RedisStorage, Storage
from limits.aio.strategies import (
    MovingWindowRateLimiter,
    SlidingWindowCounterRateLimiter,
)
from limits.errors import StorageError
from redis.asyncio import ConnectionPool

from pypsa_app.backend.api.deps import (
    get_current_user_optional,
    get_run_grant_optional,
)
from pypsa_app.backend.errors import TooManyRequestsError, UnavailableError
from pypsa_app.backend.models import User
from pypsa_app.backend.services.accounts.password_attempts import (
    RATE_LIMIT_UNAVAILABLE,
    PasswordAttempts,
)
from pypsa_app.backend.services.runs.tokens import RunGrant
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


def _ip_bucket(client_ip: str) -> str:
    """Return the network an address counts by, text that is no address unchanged.

    One IPv6 connection usually holds a whole /64, so its addresses share a count.
    """
    try:
        address = ip_address(client_ip)
    except ValueError:
        return client_ip
    if not isinstance(address, IPv6Address):
        return str(address)
    if address.ipv4_mapped is not None:
        return str(address.ipv4_mapped)
    # Through int, which drops a zone suffix.
    return str(IPv6Network((int(address), 64), strict=False))


def rate_limit_key(
    request: Request, user: User | None, run_id: UUID | str | None = None
) -> str:
    if user is not None:
        return f"user:{user.id}"
    if run_id is not None:
        return f"run:{run_id}"
    return f"ip:{_ip_bucket(get_client_ip(request))}"


@dataclass(frozen=True)
class RateLimiter:
    """The parsed limit tiers and the storage they are counted in."""

    storage: Storage
    strategy: SlidingWindowCounterRateLimiter
    wrong_passwords: MovingWindowRateLimiter
    default: list[RateLimitItem]
    login: list[RateLimitItem]
    expensive: list[RateLimitItem]
    feedback: list[RateLimitItem]
    store: list[RateLimitItem]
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
        wrong_passwords=MovingWindowRateLimiter(storage),
        default=parse_many(settings.ratelimit_default),
        login=parse_many(settings.ratelimit_login),
        expensive=parse_many(settings.ratelimit_expensive),
        feedback=parse_many(settings.ratelimit_feedback),
        store=parse_many(settings.ratelimit_store),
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
    fail closed on a Redis outage.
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
        raise UnavailableError(RATE_LIMIT_UNAVAILABLE) from None


async def rate_limit_default(
    request: Request, user: User | None = Depends(get_current_user_optional)
) -> None:
    await _enforce(request, user, "default")


async def rate_limit_store(
    request: Request,
    user: User | None = Depends(get_current_user_optional),
    grant: RunGrant | None = Depends(get_run_grant_optional),
) -> None:
    if request.headers.get("Authorization"):
        user = None
    await _enforce(request, user, "store", grant.run_id if grant else None)


async def rate_limit_login(request: Request) -> None:
    await _enforce(request, None, "login")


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


def password_attempts(request: Request) -> PasswordAttempts:
    """Return the wrong-password count, which only checks when limiting is off."""
    limiter: RateLimiter | None = getattr(request.app.state, "rate_limiter", None)
    return PasswordAttempts(None if limiter is None else limiter.wrong_passwords)
