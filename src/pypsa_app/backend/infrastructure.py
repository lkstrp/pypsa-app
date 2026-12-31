"""Server-mode infrastructure: the boot checks and the Redis clients."""

import ipaddress
import logging
import os
import urllib.parse

import redis
import redis.asyncio as aioredis
from redis.connection import parse_url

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
    check_redis_password(settings.infra.redis_url)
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


def check_redis_password(url: str) -> None:
    """Refuse a Redis URL without a password, never quoting the URL."""
    try:
        password = parse_url(url).get("password")
    except ValueError:
        # The parser's message can quote a part of the password.
        msg = f"{env_var('infra.redis_url')} is not a valid Redis URL"
        raise RuntimeError(msg) from None
    if not password:
        msg = (
            f"{env_var('infra.redis_url')} must carry a password "
            f"for {env_var('mode')}=server"
        )
        raise RuntimeError(msg)


def warn_unsafe_process(settings: Settings) -> None:
    """Warn that a server runs code with nothing between it and the projects."""
    if settings.is_local or settings.runs.exec_runtime != "unsafe-process":
        return
    logger.warning(
        "%s=unsafe-process: code runs without isolation, so users and the "
        "assistant can read and change every project's files",
        env_var("runs.exec_runtime"),
    )


def warn_forwarded_allow_ips(settings: Settings) -> None:
    """Warn when uvicorn takes the client address from anybody's header."""
    if settings.is_local:
        return
    trusted = os.environ.get("FORWARDED_ALLOW_IPS", "")
    if trusted != "*" and not any(
        _is_whole_internet(entry.strip()) for entry in trusted.split(",")
    ):
        return
    logger.warning(
        "FORWARDED_ALLOW_IPS trusts every address, so visitors can make up their "
        "own and get around the rate limits; set it to the address or network of "
        "your proxy"
    )


def _is_whole_internet(entry: str) -> bool:
    try:
        return "/" in entry and ipaddress.ip_network(entry).prefixlen == 0
    except ValueError:
        return False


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
