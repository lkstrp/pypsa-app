"""Retention sweep: spans and eval interviews past the stored retention days."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import httpx

from console.client import AppError

if TYPE_CHECKING:
    from console.client import AppClient
    from console.config import ConsoleConfig
    from console.store.batches import BatchStore
    from console.store.schedules import ScheduleStore
    from console.store.sessions import SessionStore
    from console.store.spans import SpanStore

logger = logging.getLogger(__name__)


async def run_once(
    spans: SpanStore,
    batches: BatchStore,
    schedules: ScheduleStore,
    client: AppClient,
    config: ConsoleConfig,
    sessions: SessionStore,
    *,
    now: datetime | None = None,
) -> None:
    """Delete what is older than `retention_days`, 90 days by default.

    A saved null keeps everything.

    Spans go from the span store. A session left without spans loses its record,
    which holds content from them; the others are marked stale. Each expired
    eval interview loses its app project and session and is marked `deleted_at`.
    Batch, trial, outcome and branch-tree rows are never touched. A failed interview
    is logged and tried again next pass.
    """
    days = await asyncio.to_thread(
        lambda: schedules.settings(config.priced_models()).retention_days
    )
    if days is None:
        return
    at = now or datetime.now(UTC)
    cutoff = at - timedelta(days=days)
    removed = await asyncio.to_thread(
        spans.delete_older_than, int(cutoff.timestamp() * 10**9)
    )
    await asyncio.to_thread(_forget_records, spans, sessions, removed)
    if removed:
        logger.info("sweep: retention removed %d session(s)", len(removed))
    await _sweep_interviews(batches, client, cutoff)


def _forget_records(
    spans: SpanStore, sessions: SessionStore, removed: list[str]
) -> None:
    gone = [sid for sid in removed if not spans.has_session(sid)]
    for session_id in gone:
        sessions.delete_record(session_id)
    sessions.mark_stale(set(removed) - set(gone))


async def _sweep_interviews(
    batches: BatchStore, client: AppClient, cutoff: datetime
) -> None:
    try:
        if not await client.has_admin():
            logger.warning("sweep: no admin rights, deleting no eval interviews")
            return
    except (AppError, httpx.HTTPError):
        logger.exception("sweep: admin probe failed, deleting no eval interviews")
        return
    expired = await asyncio.to_thread(batches.expired_interviews, cutoff)
    for row in expired:
        try:
            if row.session_id is not None:
                await client.admin_delete_session(row.session_id)
            if row.project_id is not None:
                await client.delete_project(row.project_id)
        except (AppError, httpx.HTTPError):
            logger.exception(
                "sweep: deleting %s/%s failed, retrying next sweep",
                row.batch,
                row.interview,
            )
            continue
        await asyncio.to_thread(
            batches.mark_deleted, row.batch, row.interview, datetime.now(UTC)
        )
    if expired:
        logger.info("sweep: processed %d expired eval interview(s)", len(expired))


async def sweep_forever(
    spans: SpanStore,
    batches: BatchStore,
    schedules: ScheduleStore,
    client: AppClient,
    config: ConsoleConfig,
    sessions: SessionStore,
) -> None:
    """Run the sweep now and every `sweep_interval_s`, surviving errors."""
    while True:
        try:
            await run_once(spans, batches, schedules, client, config, sessions)
        except Exception:
            logger.exception("sweep failed")
        await asyncio.sleep(config.sweep_interval_s)
