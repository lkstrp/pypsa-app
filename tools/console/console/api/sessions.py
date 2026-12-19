"""The merged session list: store spans + the app + eval batch membership.

One row per session, the union of the store's session ids (from ingested
spans) and the app's own session list, keyed by id.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx

from console.api.schemas import SessionRow
from console.client import AppError, TokenTotals
from console.evals.pins import models_label
from console.evals.results import cache_stats

if TYPE_CHECKING:
    from console.client import AppClient
    from console.store.batches import BatchStore
    from console.store.spans import SpanStore

logger = logging.getLogger(__name__)

_INPUT_TOKENS_ATTR = "gen_ai.usage.input_tokens"
_OUTPUT_TOKENS_ATTR = "gen_ai.usage.output_tokens"
_OPERATION_ATTR = "gen_ai.operation.name"
_CHAT_OPERATION = "chat"
_CACHE_READ_ATTRS = (
    "gen_ai.usage.cache_read.input_tokens",
    "gen_ai.usage.details.cache_read_tokens",
)
_USER_HASH_ATTR = "pypsa_app.user_hash"
_PROJECT_HASH_ATTR = "pypsa_app.project_hash"


def models_text(app_row: dict[str, Any]) -> str | None:
    """Return the app row's `node_models` as a `models_label`, None when it has none."""
    node_models = app_row.get("node_models")
    return models_label(node_models) if node_models else None


def _ns_to_datetime(nanoseconds: int) -> datetime:
    return datetime.fromtimestamp(nanoseconds / 1e9, tz=UTC)


def parse_app_datetime(value: str | None) -> datetime | None:
    """Parse an app timestamp, treating an offset-less string as UTC.

    The real app stores `created_at`/`updated_at` as naive UTC (its ORM
    strips tzinfo) and serializes them without an offset; an offset-carrying
    string is also accepted and kept as-is. Every `SessionRow` timestamp must
    be tz-aware so it can compare against `last_span_at` (from ns epoch span
    times) without `max()` raising.
    """
    if value is None:
        return None
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _last_activity(
    updated_at: datetime | None, last_span_at: datetime | None
) -> datetime | None:
    if updated_at is None:
        return last_span_at
    if last_span_at is None:
        return updated_at
    return max(updated_at, last_span_at)


def _cache_read(attributes: dict[str, Any]) -> int:
    for key in _CACHE_READ_ATTRS:
        if attributes.get(key) is not None:
            return int(attributes[key])
    return 0


def _span_stats(
    store: SpanStore, session_id: str
) -> tuple[int, int, int, TokenTotals, datetime | None]:
    """Return turns, input, output, chat-span cache totals and last span time.

    Input and output tokens are summed over every span of every turn's trace
    (the plotter's chat spans included), not just the `turn` row itself. The
    cache totals (`input` and `cache_read`) sum over the `chat` spans only,
    one per model request, so the hit rate does not double count.
    """
    turn_rows = store.turn_spans(session_id)
    input_tokens = 0
    output_tokens = 0
    chat_input = 0
    cache_read = 0
    last_end_ns: int | None = None
    for turn in turn_rows:
        for span in store.spans_for_trace(turn.trace_id):
            input_tokens += int(span.attributes.get(_INPUT_TOKENS_ATTR) or 0)
            output_tokens += int(span.attributes.get(_OUTPUT_TOKENS_ATTR) or 0)
            if span.attributes.get(_OPERATION_ATTR) == _CHAT_OPERATION:
                chat_input += int(span.attributes.get(_INPUT_TOKENS_ATTR) or 0)
                cache_read += _cache_read(span.attributes)
            if last_end_ns is None or span.end_ns > last_end_ns:
                last_end_ns = span.end_ns
    last_span_at = None if last_end_ns is None else _ns_to_datetime(last_end_ns)
    cache = TokenTotals(input=chat_input, cache_read=cache_read)
    return len(turn_rows), input_tokens, output_tokens, cache, last_span_at


def _latest_hashes(store: SpanStore, session_id: str) -> tuple[str | None, str | None]:
    """Return the owner and project hashes of the session's latest turn span."""
    turn_rows = store.turn_spans(session_id)
    if not turn_rows:
        return None, None
    attributes = turn_rows[-1].attributes
    owner = attributes.get(_USER_HASH_ATTR)
    project = attributes.get(_PROJECT_HASH_ATTR)
    return (
        str(owner) if owner is not None else None,
        str(project) if project is not None else None,
    )


async def _app_sessions(client: AppClient) -> dict[str, dict[str, Any]]:
    """Return the app's sessions keyed by id, or empty when it is unreachable.

    The admin list is used when the account may read it, else the account's
    own.

    An unreachable or erroring app degrades the whole list to span-derived
    rows rather than failing the request.
    """
    try:
        rows = await client.admin_sessions()
        if rows is None:
            rows = await client.list_sessions()
    except (httpx.HTTPError, AppError):
        logger.warning(
            "could not list app sessions, degrading to span-derived rows",
            exc_info=True,
        )
        return {}
    return {str(row["id"]): row for row in rows}


def _sort_key(row: SessionRow) -> tuple[int, float]:
    """None last; among the rest, descending by last_activity."""
    if row.last_activity is None:
        return (1, 0.0)
    return (0, -row.last_activity.timestamp())


async def list_sessions(
    store: SpanStore,
    client: AppClient,
    batches: BatchStore,
    *,
    batch: str | None = None,
    status: str | None = None,
) -> list[SessionRow]:
    """Return the union of the store's and the app's sessions, one row each.

    App fields apply when the app knows the session (`known_to_app`
    accordingly); `turns`, token totals and `last_span_at` come from the
    store's spans; `batch`/`interview`/`status` come from the batch store.
    `batch`/`status` filter on an exact membership match; a
    session without membership matches neither filter. Sorted by
    `last_activity` descending, `None` last.
    """
    membership = batches.membership()
    app_sessions = await _app_sessions(client)
    session_ids = set(app_sessions) | set(store.session_ids())

    rows: list[SessionRow] = []
    for session_id in session_ids:
        app_row = app_sessions.get(session_id)
        member = membership.get(session_id)

        if batch is not None and (member is None or member.batch != batch):
            continue
        if status is not None and (member is None or member.status != status):
            continue

        turns, input_tokens, output_tokens, cache, last_span_at = _span_stats(
            store, session_id
        )
        stats = cache_stats(cache, turns, None)
        owner_hash, project_hash = _latest_hashes(store, session_id)
        updated_at = parse_app_datetime(app_row["updated_at"]) if app_row else None

        rows.append(
            SessionRow(
                id=session_id,
                name=app_row["name"] if app_row else None,
                models=models_text(app_row) if app_row else None,
                project_id=app_row["project_id"] if app_row else None,
                created_at=parse_app_datetime(app_row.get("created_at"))
                if app_row
                else None,
                updated_at=updated_at,
                known_to_app=app_row is not None,
                owner_hash=owner_hash,
                project_hash=project_hash,
                turns=turns,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cache_read_tokens=stats.cache_read_tokens,
                cache_hit_rate=stats.cache_hit_rate,
                last_span_at=last_span_at,
                last_activity=_last_activity(updated_at, last_span_at),
                batch=member.batch if member else None,
                interview=member.interview if member else None,
                status=member.status if member else None,
                eval=member is not None,
            )
        )

    rows.sort(key=_sort_key)
    return rows


async def get_session(
    store: SpanStore,
    client: AppClient,
    batches: BatchStore,
    session_id: str,
) -> SessionRow | None:
    """Return one `SessionRow` for `session_id`.

    Returns `None` when neither the store's spans nor the app know it.
    """
    for row in await list_sessions(store, client, batches):
        if row.id == session_id:
            return row
    return None
