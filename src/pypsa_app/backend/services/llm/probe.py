"""The httpx calls to the model endpoints. No database, no rows."""

import asyncio
import json
import logging
import threading
from concurrent.futures import Future
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

import httpx

from pypsa_app.backend.models import utcnow
from pypsa_app.backend.schemas.settings import AgentConnectionTestResult

logger = logging.getLogger(__name__)

PROBE_MESSAGE_LIMIT = 300
REPLY_MAX_BYTES = 1024 * 1024
REPLY_DEADLINE_SECONDS = 15.0
MODEL_ID_LIMIT = 512

# One fetched model id with its optional context length, in endpoint order.
FetchedModel = tuple[str, int | None]


@dataclass(frozen=True)
class Connection:
    base_url: str
    api_key: str | None


@dataclass(frozen=True)
class ProbeResult:
    ok: bool
    message: str | None
    checked_at: datetime
    # The HTTP status, None when the endpoint was not reached.
    status: int | None


def refusal_text(raw: str) -> str:
    """Return the provider's own sentence from a JSON body, else the trimmed text."""
    try:
        data = json.loads(raw)
    except ValueError:
        return raw.strip()
    if isinstance(data, dict):
        err = data.get("error")
        found = err.get("message") if isinstance(err, dict) else data.get("message")
        if isinstance(found, str) and found.strip():
            return found.strip()
    return raw.strip()


def _reply_text(resp: httpx.Response, body: bytes) -> str:
    return body.decode(resp.encoding or "utf-8", errors="replace")


def _redact(message: str | None, api_key: str | None) -> str | None:
    """Hide the key a provider may echo back in its refusal body."""
    if message is None or not api_key:
        return message
    return message.replace(api_key, "***")


async def _read_reply(
    method: str, url: str, api_key: str | None, deadline: float, payload: object
) -> tuple[httpx.Response, bytes | None]:
    """Request `url` within the deadline, the body None once it passes the size limit.

    The body is read raw so a compressed reply cannot expand past the limit.
    """
    headers = {"Accept-Encoding": "identity"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    body = bytearray()
    async with (
        asyncio.timeout(deadline),
        httpx.AsyncClient(timeout=10.0) as client,
        client.stream(method, url, headers=headers, json=payload) as resp,
    ):
        async for chunk in resp.aiter_raw():
            body += chunk
            if len(body) > REPLY_MAX_BYTES:
                return resp, None
    return resp, bytes(body)


def _fetch_reply(
    method: str,
    url: str,
    api_key: str | None,
    deadline: float,
    payload: object = None,
) -> tuple[httpx.Response, bytes | None]:
    """Run `_read_reply` on a daemon thread, waiting no longer than the deadline.

    `asyncio.run` joins its DNS lookup thread, which no timeout can cancel.
    """
    future: Future[tuple[httpx.Response, bytes | None]] = Future()

    def fetch() -> None:
        try:
            future.set_result(
                asyncio.run(_read_reply(method, url, api_key, deadline, payload))
            )
        except Exception as exc:  # noqa: BLE001 raised again by future.result
            future.set_exception(exc)

    threading.Thread(target=fetch, name="llm-probe", daemon=True).start()
    return future.result(timeout=deadline)


def list_endpoint_models(
    connection: Connection, *, deadline: float = REPLY_DEADLINE_SECONDS
) -> tuple[list[FetchedModel] | None, str | None, int | None]:
    """Run one `GET {base_url}/models`, returning (models, error label, HTTP status).

    The status is None on a transport error.
    """
    url = connection.base_url.rstrip("/") + "/models"
    try:
        resp, body = _fetch_reply("GET", url, connection.api_key, deadline)
        if body is None:
            logger.warning("The model list from %s is over the size limit", url)
            return None, "The model list reply is over 1 MiB", None
        if not resp.is_success:
            logger.warning("Could not list models from %s: %s", url, resp.status_code)
            code = resp.status_code
            text = refusal_text(_reply_text(resp, body))[:PROBE_MESSAGE_LIMIT]
            return None, text or f"HTTP {code}", code
        data = json.loads(body).get("data", [])
        models: list[FetchedModel] = []
        for entry in data:
            if not isinstance(entry, dict):
                continue
            model_id = entry.get("id")
            if not isinstance(model_id, str) or not (
                0 < len(model_id) <= MODEL_ID_LIMIT
            ):
                continue
            context_length = entry.get("context_length")
            models.append(
                (
                    model_id,
                    context_length if isinstance(context_length, int) else None,
                )
            )
    except Exception as exc:
        logger.warning("Could not list models from %s", url, exc_info=True)
        return None, type(exc).__name__, None
    return models, None, None


def probe_model(
    connection: Connection, model_id: str, *, deadline: float = REPLY_DEADLINE_SECONDS
) -> ProbeResult:
    """One minimal chat completion against `model_id`, ok or refused."""
    url = connection.base_url.rstrip("/") + "/chat/completions"
    payload = {
        "model": model_id,
        "messages": [{"role": "user", "content": "Hi"}],
        "max_tokens": 1,
    }
    ok = False
    status: int | None = None
    message: str | None
    try:
        resp, body = _fetch_reply("POST", url, connection.api_key, deadline, payload)
        status = resp.status_code
        ok = resp.is_success and body is not None
        if body is None:
            logger.warning("The reply from %s is over the size limit", url)
            message = "The reply is over 1 MiB"
        elif ok:
            message = None
        else:
            text = refusal_text(_reply_text(resp, body))[:PROBE_MESSAGE_LIMIT]
            message = text or f"HTTP {status}"
    except Exception as exc:
        logger.warning("Could not probe model %s at %s", model_id, url, exc_info=True)
        message = f"Could not reach the endpoint: {type(exc).__name__}"
    return ProbeResult(ok=ok, message=message, checked_at=utcnow(), status=status)


def connection_test_result(
    fetched: list[FetchedModel] | None,
    label: str | None,
    status: int | None,
    api_key: str | None,
) -> AgentConnectionTestResult:
    """Return the test-button outcome for one `list_endpoint_models` result."""
    if fetched is not None:
        return AgentConnectionTestResult(
            outcome="ok", model_count=len(fetched), status_code=None, message=None
        )
    outcome: Literal["key_rejected", "unreachable"] = (
        "key_rejected" if status in (401, 403) else "unreachable"
    )
    return AgentConnectionTestResult(
        outcome=outcome,
        model_count=None,
        status_code=status,
        message=_redact(label, api_key),
    )


def test_connection(connection: Connection) -> AgentConnectionTestResult:
    """List the endpoint's models without writing anything.

    `ok` means reachable, not that the key was accepted.
    """
    fetched, label, status = list_endpoint_models(connection)
    return connection_test_result(fetched, label, status, connection.api_key)
