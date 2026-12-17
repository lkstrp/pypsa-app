"""Server-mode infrastructure: the stack check and the Redis clients."""

import redis
import redis.asyncio as aioredis

from pypsa_app.backend.settings import Settings, env_var


def redis_client(url: str) -> redis.Redis:
    """Return a sync Redis client on a lazy pool, replies decoded to str."""
    return redis.Redis.from_url(url, decode_responses=True)


def async_redis_client(url: str) -> aioredis.Redis:
    """Return an asyncio Redis client on a lazy pool, replies decoded to str."""
    return aioredis.Redis.from_url(url, decode_responses=True)


def check_server_infrastructure(settings: Settings) -> None:
    """Refuse to boot server mode without the full stack. Local mode needs none.

    Auth is always on and the first-run setup page provisions the initial admin,
    so no auth method is set in env.
    """
    if settings.is_local:
        return
    if not settings.infra.database_url.startswith("postgresql"):
        msg = (
            f"{env_var('infra.database_url')} must be a postgresql URL "
            f"for {env_var('mode')}=server"
        )
        raise RuntimeError(msg)
    if not settings.infra.redis_url:
        msg = f"{env_var('infra.redis_url')} is required for {env_var('mode')}=server"
        raise RuntimeError(msg)
    needs_exec_host = settings.runs.exec_runtime != "disabled"
    if (needs_exec_host or settings.runs.exec_host_url) and not (
        settings.runs.exec_host_url and settings.runs.exec_host_secret
    ):
        msg = (
            f"{env_var('runs.exec_host_url')} and {env_var('runs.exec_host_secret')} "
            f"are required when {env_var('runs.exec_runtime')} is not 'disabled', "
            f"and {env_var('runs.exec_host_secret')} whenever "
            f"{env_var('runs.exec_host_url')} is set"
        )
        raise RuntimeError(msg)
