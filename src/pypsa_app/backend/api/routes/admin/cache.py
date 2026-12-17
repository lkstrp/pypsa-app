"""Admin routes for inspecting and clearing the Redis cache."""

from typing import Annotated

from fastapi import APIRouter, Depends

from pypsa_app.backend import cache
from pypsa_app.backend.api.deps import require_admin
from pypsa_app.backend.models import User
from pypsa_app.backend.schemas.cache import ClearCacheResponse, RedisStatsResponse

router = APIRouter()


@router.get("/redis/stats")
def get_redis_stats(
    user: Annotated[User, Depends(require_admin)],  # noqa: ARG001 auth dependency gates the route
) -> RedisStatsResponse:
    """Get Redis cache statistics."""
    return cache.redis_stats()


@router.delete("/redis")
def clear_redis_cache(
    user: Annotated[User, Depends(require_admin)],
) -> ClearCacheResponse:
    """Clear all Redis cache."""
    return cache.clear_redis_cache(user)
