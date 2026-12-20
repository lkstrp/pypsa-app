"""The weekly review sample, its queue and the persona draft of a session."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Literal, cast

import yaml
from pydantic import BaseModel

from console.api.conversation_schemas import AskCard, UserText
from console.api.schemas import SessionRow  # noqa: TC001 (pydantic field type)
from console.api.sessions import (
    idle_window,
    iso_week,
    list_rows,
    listed_record,
    session_row,
)
from console.evals.personas import Persona

if TYPE_CHECKING:
    from starlette.datastructures import State

    from console.api.conversation_schemas import Conversation
    from console.api.session_record import SessionRecord

PickedBy = Literal["random", "signal"]
_WINDOW = timedelta(days=7)


class ReviewItem(BaseModel):
    row: SessionRow
    picked_by: PickedBy
    labelled: bool


class ReviewQueue(BaseModel):
    week: str
    total: int
    labelled: int
    items: list[ReviewItem]


class LabelIn(BaseModel):
    outcome: str
    outcome_confirmed: bool
    failure_modes: list[str]
    note: str


def pick_sample(
    rows: list[SessionRow], week: str, size: int = 30, by_signal: int = 20
) -> list[tuple[str, PickedBy]]:
    """Pick the week's sample from non-eval `rows`, signals first, seeded by week."""
    rng = random.Random(week)  # noqa: S311
    pool = sorted((r for r in rows if not r.eval), key=lambda r: r.id)
    rng.shuffle(pool)
    flagged = sorted(
        (r for r in pool if r.signals),
        key=lambda r: -sum(s.count for s in r.signals),
    )[:by_signal]
    picks: list[tuple[str, PickedBy]] = [(r.id, "signal") for r in flagged]
    taken = {r.id for r in flagged}
    rest = [r for r in pool if r.id not in taken]
    drawn = rng.sample(rest, min(size - len(picks), len(rest)))
    picks.extend((r.id, "random") for r in drawn)
    return picks


def ensure_week(state: State, now: datetime) -> str:
    """Return the week key, creating the week's sample on first read.

    A running batch's interviews are recorded only when they finish, so until
    then their sessions look like real ones: no sample is pinned while one runs.
    """
    week = iso_week(now)
    running = any(b.state == "running" for b in state.batches.active())
    if not running and not state.sessions.has_sample(week):
        rows = [r for r in list_rows(state) if now - _WINDOW <= r.last_activity <= now]
        state.sessions.put_sample(week, pick_sample(rows, week))
    return week


def review_queue(state: State, now: datetime | None = None) -> ReviewQueue:
    now = now or datetime.now(UTC)
    week = ensure_week(state, now)
    picks = state.sessions.sample(week)
    labels = state.sessions.labels(sid for sid, _ in picks)
    idle = idle_window(state)
    items: list[ReviewItem] = []
    for session_id, picked_by in picks:
        record = listed_record(state, session_id)
        if record is None:
            continue
        items.append(
            ReviewItem(
                row=session_row(record, now, idle),
                picked_by=cast("PickedBy", picked_by),
                labelled=session_id in labels,
            )
        )
    items.sort(key=lambda i: i.row.last_activity, reverse=True)
    return ReviewQueue(
        week=week,
        total=len(items),
        labelled=sum(i.labelled for i in items),
        items=items,
    )


def persona_draft(record: SessionRecord, conversation: Conversation) -> str | None:
    """Return a one-entry persona YAML list, or `None` without user text."""
    texts: list[str] = []
    others: list[str] = []
    for turn in conversation.turns:
        for item in turn.items:
            if isinstance(item, UserText) and item.text:
                texts.append(item.text)
            elif isinstance(item, AskCard):
                others.extend(
                    q.answer.other_text
                    for q in item.questions
                    if q.answer is not None and q.answer.other_text
                )
    if not texts:
        return None
    entry = {
        "kind": "study",
        "tier": "capability",
        # The persona needs a topic and country, which a session without a tile lacks.
        "topic": record.tile or "TODO-topic",
        "country": "XX",
        "situation": f"A user like session {record.session_id}; describe who they are.",
        "opener": texts[0],
        "hidden_details": [*texts[1:], *others],
        "expect": {"stage": "results"},
    }
    Persona.model_validate(entry)
    return yaml.safe_dump([entry], sort_keys=False, allow_unicode=True)
