"""Server-mode infrastructure: the boot checks and the Redis clients."""

import logging
import os
import urllib.parse

import redis
import redis.asyncio as aioredis

from pypsa_app.backend.settings import Settings, env_var

logger = logging.getLogger(__name__)

ASYNC_SOCKET_TIMEOUT = 30.0
"""Read timeout of the async client, above the longest blocking read (SSE_WAIT)."""


def redis_client(url: str) -> redis.Redis:
    """Return a sync Redis client on a lazy pool, replies decoded to str."""
    return redis.Redis.from_url(url, decode_responses=True)


def async_redis_client(url: str) -> aioredis.Redis:
    """Return an asyncio Redis client on a lazy pool, replies decoded to str.

    The read timeout outlasts blocking reads, which redis-py 8's 5 s default
    cuts short, yet still bounds a read on a dead connection.
    """
    return aioredis.Redis.from_url(
        url, decode_responses=True, socket_timeout=ASYNC_SOCKET_TIMEOUT
    )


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


# Remove one release after the OTLP bearer fallback was dropped.
def warn_dropped_feedback_bearer_fallback(settings: Settings) -> None:
    """Warn when an explicit sink without a token used to get the OTLP bearer."""
    if (
        not settings.feedback_enabled
        or "feedback_sink" not in settings.infra.model_fields_set
    ):
        return
    if settings.feedback_sink_bearer is not None or not _otlp_has_bearer():
        return
    logger.warning(
        "OTEL_EXPORTER_OTLP_HEADERS carries a bearer, which is no longer sent to "
        "the feedback sink; set %s to keep feedback authenticated",
        env_var("infra.feedback_sink_token"),
    )


def _otlp_has_bearer() -> bool:
    for entry in os.environ.get("OTEL_EXPORTER_OTLP_HEADERS", "").split(","):
        name, _, value = entry.partition("=")
        if name.strip().lower() == "authorization":
            scheme, _, token = urllib.parse.unquote(value.strip()).partition(" ")
            if scheme.lower() == "bearer" and token.strip():
                return True
    return False
