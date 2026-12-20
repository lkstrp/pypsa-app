"""Session records, rows and the routes' shared reads, computed from spans.

Records are cached in the session store and recomputed on read once marked stale.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import yaml
from pydantic import TypeAdapter

from console.api.conversation import (
    MalformedSpanError,
    build_conversation,
    is_chat,
    parse_json,
)
from console.api.conversation_schemas import (
    Conversation,
    RunRef,
)
from console.api.schemas import (
    ArtifactsView,
    RunRefView,
    SessionRow,
    ToolsetUse,
)
from console.api.session_record import (
    EvalVerdict,
    SessionRecord,
    calls,
    derive_record,
    resolve_outcome,
    walk,
)
from console.evals.outcome import ExpectationResult
from console.store.spans import TOOL_DEFINITIONS_HASH_ATTR

if TYPE_CHECKING:
    from starlette.datastructures import State

    from console.store.spans import SpanRecord

logger = logging.getLogger(__name__)

_EXPECTATIONS = TypeAdapter(list[ExpectationResult])
_BUNDLE_TOOL = "write_bundle"
_AGENT_NAME_ATTR = "gen_ai.agent.name"


def iso_week(now: datetime) -> str:
    """Return the ISO week key (`2026-W51`) the review sample is stored under."""
    return now.strftime("%G-W%V")


def current_week(now: datetime | None = None) -> str:
    return iso_week(now or datetime.now(UTC))


def _model_names(spans: list[SpanRecord]) -> tuple[str, ...]:
    return tuple(
        sorted(
            {
                str(s.attributes["gen_ai.request.model"])
                for s in spans
                if s.attributes.get("gen_ai.request.model")
            }
        )
    )


def _verdict(state: State, session_id: str) -> EvalVerdict | None:
    trial = state.batches.trial_for_session(session_id)
    if trial is None:
        return None
    return EvalVerdict(
        batch=trial.batch,
        interview=trial.interview,
        case=trial.case_name,
        passed=trial.passed,
        expectations=_EXPECTATIONS.validate_json(trial.expectations),
    )


def fresh_record(state: State, session_id: str) -> SessionRecord | None:
    """Return the session's record, recomputing it when missing or stale."""
    sessions = state.sessions
    spans_store = state.store
    verdict = _verdict(state, session_id)
    held = sessions.record(session_id)
    if held is not None and not held[1]:
        record = SessionRecord.model_validate_json(held[0])
        if record.eval == verdict:
            return record
    signature = spans_store.session_signature(session_id)
    spans = spans_store.spans_for_session(session_id)
    if not spans:
        sessions.delete_record(session_id)
        return None
    conversation = build_conversation(session_id, spans)
    prices = {
        model: price
        for model, price in state.schedules.settings(_model_names(spans)).prices.items()
        if price is not None
    }
    record = derive_record(session_id, spans, conversation, prices, verdict)
    sessions.put_record(session_id, record.model_dump_json())
    # A span ingested during the compute is re-marked stale by the changed signature.
    if spans_store.session_signature(session_id) != signature:
        sessions.mark_stale([session_id])
    return record


def listed_record(state: State, session_id: str) -> SessionRecord | None:
    """Return the session's record for a list, None when it has none.

    A malformed span leaves its session out of the list and is logged, so one
    bad session does not fail the list; its own page still fails on it.
    """
    try:
        return fresh_record(state, session_id)
    except MalformedSpanError:
        logger.exception("session %s left out of the list", session_id)
        return None


def idle_window(state: State) -> timedelta:
    """Return how long a session may sit untouched before it counts as abandoned."""
    settings = state.schedules.settings(state.config.priced_models())
    return timedelta(hours=settings.idle_hours)


def session_row(record: SessionRecord, now: datetime, idle: timedelta) -> SessionRow:
    return SessionRow(
        id=record.session_id,
        name=record.name,
        source=record.source,
        user_hash=record.user_hash,
        stage=record.stage,
        outcome=resolve_outcome(record, now, idle),
        signals=record.signals,
        turns=record.turns,
        last_activity=record.last_activity,
        batch=record.eval.batch if record.eval else None,
        interview=record.eval.interview if record.eval else None,
        eval=record.eval is not None,
    )


def list_rows(
    state: State,
    *,
    source: str | None = None,
    outcome: str | None = None,
    stage: str | None = None,
    signal: str | None = None,
    batch: str | None = None,
) -> list[SessionRow]:
    """Return every stored session's row, newest activity first, filtered exactly."""
    now = datetime.now(UTC)
    idle = idle_window(state)
    rows: list[SessionRow] = []
    for session_id in state.store.session_ids():
        record = listed_record(state, session_id)
        if record is None:
            continue
        row = session_row(record, now, idle)
        if source is not None and row.source != source:
            continue
        if outcome is not None and row.outcome.kind != outcome:
            continue
        if stage is not None and row.stage != stage:
            continue
        if signal is not None and all(s.kind != signal for s in row.signals):
            continue
        if batch is not None and row.batch != batch:
            continue
        rows.append(row)
    rows.sort(key=lambda r: r.last_activity, reverse=True)
    return rows


def conversation_of(state: State, session_id: str) -> Conversation | None:
    spans = state.store.spans_for_session(session_id)
    return build_conversation(session_id, spans) if spans else None


def artifacts_view(conversation: Conversation) -> ArtifactsView:
    """Return the YAML of the latest `write_bundle` call's `bundle` argument."""
    bundle: Any = None
    for turn in conversation.turns:
        for call in calls(turn.items):
            if call.name != _BUNDLE_TOOL or call.arguments is None:
                continue
            arguments = parse_json(call.arguments)
            if isinstance(arguments, dict) and arguments.get("bundle") is not None:
                bundle = arguments["bundle"]
    if bundle is None:
        return ArtifactsView(bundle=None)
    return ArtifactsView(bundle=yaml.safe_dump(bundle, sort_keys=False))


def run_views(conversation: Conversation) -> list[RunRefView]:
    """One view per run, from its first reference.

    `close_study` names the run `submit_bundle` started, and the first carries
    the name and the turn that started it.
    """
    views: dict[str, RunRefView] = {}
    for turn in conversation.turns:
        for item in walk(turn.items):
            if isinstance(item, RunRef) and item.run_id not in views:
                views[item.run_id] = RunRefView(
                    run_id=item.run_id, name=item.name, turn_index=turn.index
                )
    return list(views.values())


def toolsets(conversation: Conversation, spans: list[SpanRecord]) -> list[ToolsetUse]:
    """One entry per chat span: its tool-definitions hash and whether it changed.

    Each call is compared with the same agent's call before, since a subagent's
    calls interleave with the main agent's. An agent's first call is never a change.
    """
    turn_of = {t.trace_id: t.index for t in conversation.turns}
    uses: list[ToolsetUse] = []
    previous: dict[str | None, str | None] = {}
    for span in sorted(spans, key=lambda s: s.start_ns):
        if not is_chat(span):
            continue
        agent = span.attributes.get(_AGENT_NAME_ATTR)
        agent = None if agent is None else str(agent)
        digest = span.attributes.get(TOOL_DEFINITIONS_HASH_ATTR)
        digest = None if digest is None else str(digest)
        seen = agent in previous
        before = previous.get(agent)
        uses.append(
            ToolsetUse(
                span_id=span.span_id,
                turn_index=turn_of.get(span.trace_id, 0),
                agent=agent,
                hash=digest,
                previous_hash=before,
                changed=seen and digest != before,
            )
        )
        previous[agent] = digest
    return uses
