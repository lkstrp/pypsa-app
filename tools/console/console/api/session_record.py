"""The per-session record, a pure function of a session's spans and conversation."""

from __future__ import annotations

import difflib
import itertools
import json
import re
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field

from console.api.conversation import is_chat, messages_of
from console.api.conversation_schemas import (
    AskCard,
    Conversation,
    Item,
    ReportRef,
    RunRef,
    ToolCall,
    ToolGroup,
    UserText,
)
from console.client import TokenTotals
from console.evals.outcome import ExpectationResult  # noqa: TC001
from console.evals.pricing import PriceTable, price_tokens

if TYPE_CHECKING:
    from console.store.spans import SpanRecord

Stage = Literal["scoping", "bundle", "run", "results"]
Ending = Literal["report", "run", "errored"]

_INPUT = "gen_ai.usage.input_tokens"
_OUTPUT = "gen_ai.usage.output_tokens"
_CACHE_READ = (
    "gen_ai.usage.details.cache_read_input_tokens",
    "gen_ai.usage.cache_read.input_tokens",
    "gen_ai.usage.details.cache_read_tokens",
)
_CACHE_WRITE = (
    "gen_ai.usage.details.cache_creation_input_tokens",
    "gen_ai.usage.cache_creation.input_tokens",
    "gen_ai.usage.details.cache_write_tokens",
)
_MODEL = "gen_ai.request.model"
# The tile id as the step's received JSON renders it, its quotes escaped when the
# block sits JSON-encoded inside the attribute.
_TILE = re.compile(
    r'You were handed this when the step opened:.*?\\?"topic\\?": \\?"([\w-]+)',
    re.DOTALL,
)
_NAME_CHARS = 60
_REPHRASE_RATIO = 0.6
# The calls that hand over to another stage, named after it.
_GRAPH_STAGES = ("chat", "study_scope", "study_change", "study_bundle", "study_results")
_REPORT_TOOLS = ("save_document", "edit_report", "create_report")


class AnswerRecord(BaseModel):
    key: str
    values: list[str]
    other: str | None = None


class Signal(BaseModel):
    kind: Literal["rephrase", "regenerate", "cancel", "tool_error", "report"]
    count: int


class EvalVerdict(BaseModel):
    batch: str
    interview: str
    case: str
    passed: bool | None
    expectations: list[ExpectationResult] = Field(default_factory=list)


class SessionRecord(BaseModel):
    session_id: str
    name: str | None
    source: str
    user_hash: str | None
    project_hash: str | None
    model: str | None
    level: Literal["content", "metadata"]
    stage: Stage | None
    turns: int
    model_calls: int
    tool_calls: int
    tool_errors: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    cache_hit_rate: float | None
    cost_eur: float | None
    duration_s: float
    first_activity: datetime
    last_activity: datetime
    tile: str | None
    answers: list[AnswerRecord]
    regenerates: int
    reports: list[str]
    runs: list[str]
    signals: list[Signal]
    ending: Ending | None
    eval: EvalVerdict | None


class Outcome(BaseModel):
    kind: Literal["finished", "abandoned", "errored", "active", "eval"]
    label: str


def _ns(value: int) -> datetime:
    return datetime.fromtimestamp(value / 1e9, tz=UTC)


def _first_int(attributes: dict[str, Any], keys: tuple[str, ...]) -> int:
    for key in keys:
        if attributes.get(key) is not None:
            return int(attributes[key])
    return 0


def _tokens(span: SpanRecord) -> TokenTotals:
    attributes = span.attributes
    return TokenTotals(
        input=int(attributes.get(_INPUT) or 0),
        output=int(attributes.get(_OUTPUT) or 0),
        cache_read=_first_int(attributes, _CACHE_READ),
        cache_write=_first_int(attributes, _CACHE_WRITE),
    )


def calls(items: list[Item]) -> list[ToolCall]:
    """Every tool call of `items` in order, groups flattened, children after."""
    return [item for item in walk(items) if isinstance(item, ToolCall)]


def walk(items: list[Item]) -> list[Item]:
    found: list[Item] = []
    for item in items:
        found.append(item)
        if isinstance(item, ToolGroup):
            found.extend(walk(list(item.calls)))
        elif isinstance(item, ToolCall):
            found.extend(walk(item.children))
    return found


def _stage(conversation: Conversation) -> Stage | None:
    if not conversation.turns:
        return None
    stage: Stage = "scoping"
    run_seen = changing = False
    for turn in conversation.turns:
        for call in calls(turn.items):
            if call.failed:
                continue
            if call.name == "write_bundle" and stage == "scoping":
                stage = "bundle"
            elif call.name in _GRAPH_STAGES:
                changing = call.name == "study_change"
            # Outside the change stage `run_config` starts a run of no study.
            elif call.name == "submit_bundle" or (
                call.name == "run_config" and changing
            ):
                run_seen = True
                if stage in ("scoping", "bundle"):
                    stage = "run"
            elif call.name == "close_study" or (
                call.name in _REPORT_TOOLS
                and run_seen
                and (
                    call.name != "save_document"
                    or (
                        isinstance(call.result, dict)
                        and call.result.get("kind") == "report"
                    )
                )
            ):
                stage = "results"
    return stage


def _title(spans: list[SpanRecord]) -> str | None:
    roots = [s for s in spans if s.name == "title"]
    if not roots:
        return None
    for root in sorted(roots, key=lambda s: s.start_ns, reverse=True):
        below = {root.span_id}
        for span in sorted(spans, key=lambda s: s.start_ns):
            if span.parent_span_id in below:
                below.add(span.span_id)
        chats = [s for s in spans if s.span_id in below and is_chat(s)]
        for chat in sorted(chats, key=lambda s: s.start_ns, reverse=True):
            for message in messages_of(chat, "gen_ai.output.messages"):
                for part in message.get("parts", []):
                    text = part.get("content")
                    if part.get("type") == "text" and text and text.strip():
                        return text.strip()
    return None


def _cut(text: str) -> str:
    text = " ".join(text.split())
    if len(text) <= _NAME_CHARS:
        return text
    cut = text[:_NAME_CHARS]
    if text[_NAME_CHARS] != " ":
        head, _, _ = cut.rpartition(" ")
        cut = head or cut
    return cut.rstrip()


def _user_texts(conversation: Conversation) -> list[str]:
    return [
        item.text
        for turn in conversation.turns
        for item in turn.items
        if isinstance(item, UserText) and item.text
    ]


def _answers(conversation: Conversation) -> list[AnswerRecord]:
    found: list[AnswerRecord] = []
    for turn in conversation.turns:
        for item in walk(turn.items):
            if not isinstance(item, AskCard):
                continue
            for question in item.questions:
                answer = question.answer
                if answer is None or answer.unanswered:
                    continue
                found.append(
                    AnswerRecord(
                        key=question.key, values=answer.values, other=answer.other_text
                    )
                )
    return found


def _unanswered_call(items: list[Item]) -> bool:
    """Whether the main agent called a tool that never executed.

    Subagent calls are skipped: their output tool ends the run without an
    `execute_tool` span.
    """
    for item in items:
        calls = item.calls if isinstance(item, ToolGroup) else [item]
        for call in calls:
            if isinstance(call, ToolCall) and call.span_id is None:
                return True
    return False


def _cancels(conversation: Conversation) -> int:
    return sum(
        1
        for turn in conversation.turns
        if not turn.failed and _unanswered_call(turn.items)
    )


def _rephrases(texts: list[str]) -> int:
    count = 0
    for before, after in itertools.pairwise(texts):
        if before == after:
            continue
        if difflib.SequenceMatcher(None, before, after).ratio() >= _REPHRASE_RATIO:
            count += 1
    return count


def _tile(chats: list[SpanRecord]) -> str | None:
    if not chats:
        return None
    first = chats[0].attributes
    for key in ("gen_ai.system_instructions", "gen_ai.input.messages"):
        value = first.get(key)
        if value is None:
            continue
        text = value if isinstance(value, str) else json.dumps(value)
        found = _TILE.search(text)
        if found:
            return found.group(1)
    return None


def _dedupe(values: list[str]) -> list[str]:
    return list(dict.fromkeys(values))


def derive_record(
    session_id: str,
    spans: list[SpanRecord],
    conversation: Conversation,
    prices: PriceTable,
    eval: EvalVerdict | None,  # noqa: A002
) -> SessionRecord:
    ordered = sorted(spans, key=lambda s: s.start_ns)
    chats = [s for s in ordered if is_chat(s)]
    totals = [_tokens(s) for s in ordered]
    chat_totals = [_tokens(s) for s in chats]
    chat_input = sum(t.input for t in chat_totals)
    chat_read = sum(t.cache_read for t in chat_totals)

    costs = [
        price_tokens(t, str(c.attributes.get(_MODEL)), prices)
        for c, t in zip(chats, chat_totals, strict=True)
    ]
    cost = (
        None
        if not costs or any(c is None for c in costs)
        else sum(c for c in costs if c is not None)
    )

    turn_spans = [s for s in ordered if s.name == "turn"]
    latest_turn = turn_spans[-1].attributes if turn_spans else {}
    model = next(
        (
            str(c.attributes[_MODEL])
            for c in sorted(chats, key=lambda s: s.start_ns, reverse=True)
            if c.attributes.get(_MODEL)
        ),
        None,
    )

    items = [item for turn in conversation.turns for item in walk(turn.items)]
    reports = _dedupe([i.report_id for i in items if isinstance(i, ReportRef)])
    runs = _dedupe([i.run_id for i in items if isinstance(i, RunRef)])

    users = _user_texts(conversation)
    regenerates = 0
    if conversation.level == "content":
        regenerates = sum(
            1 for before, after in itertools.pairwise(users) if before == after
        )
    rephrases = _rephrases(users)
    cancels = _cancels(conversation)
    tool_errors = sum(t.tool_errors for t in conversation.turns)

    signals = [
        Signal(kind=kind, count=count)
        for kind, count in (
            ("rephrase", rephrases),
            ("regenerate", regenerates),
            ("cancel", cancels),
            ("tool_error", tool_errors),
            ("report", len(reports)),
        )
        if count > 0
    ]

    ending: Ending | None = None
    if reports:
        ending = "report"
    elif runs:
        ending = "run"
    elif conversation.turns and conversation.turns[-1].failed:
        ending = "errored"

    title = _title(ordered)
    first_text = users[0] if users else None
    name = title or (_cut(first_text) if first_text else None)
    service = None if not ordered else ordered[0].resource.get("service.name")
    starts = [s.start_ns for s in ordered]
    ends = [s.end_ns for s in ordered]

    return SessionRecord(
        session_id=session_id,
        name=name,
        source="eval" if eval is not None else str(service or "unknown"),
        user_hash=_opt(latest_turn.get("pypsa_app.user_hash")),
        project_hash=_opt(latest_turn.get("pypsa_app.project_hash")),
        model=model,
        level=conversation.level,
        stage=_stage(conversation),
        turns=len(conversation.turns),
        model_calls=sum(t.model_calls for t in conversation.turns),
        tool_calls=sum(t.tool_calls for t in conversation.turns),
        tool_errors=tool_errors,
        input_tokens=sum(t.input for t in totals),
        output_tokens=sum(t.output for t in totals),
        cache_read_tokens=sum(t.cache_read for t in totals),
        cache_write_tokens=sum(t.cache_write for t in totals),
        cache_hit_rate=chat_read / chat_input if chat_input else None,
        cost_eur=cost,
        duration_s=sum(t.duration_ms for t in conversation.turns) / 1000,
        first_activity=_ns(min(starts, default=0)),
        last_activity=_ns(max(ends, default=0)),
        tile=_tile(chats),
        answers=_answers(conversation),
        regenerates=regenerates,
        reports=reports,
        runs=runs,
        signals=signals,
        ending=ending,
        eval=eval,
    )


def _opt(value: Any) -> str | None:
    return None if value is None else str(value)


def empty_record(session_id: str, name: str | None, created: datetime) -> SessionRecord:
    """Return the record of a session the app holds but no span has reached yet."""
    return SessionRecord(
        session_id=session_id,
        name=name,
        source="console",
        user_hash=None,
        project_hash=None,
        model=None,
        level="content",
        stage=None,
        turns=0,
        model_calls=0,
        tool_calls=0,
        tool_errors=0,
        input_tokens=0,
        output_tokens=0,
        cache_read_tokens=0,
        cache_write_tokens=0,
        cache_hit_rate=None,
        cost_eur=None,
        duration_s=0.0,
        first_activity=created,
        last_activity=created,
        tile=None,
        answers=[],
        regenerates=0,
        reports=[],
        runs=[],
        signals=[],
        ending=None,
        eval=None,
    )


def resolve_outcome(record: SessionRecord, now: datetime, idle: timedelta) -> Outcome:
    if record.eval is not None:
        passed = record.eval.passed
        label = "unknown" if passed is None else ("passed" if passed else "failed")
        return Outcome(kind="eval", label=label)
    if record.ending == "report":
        return Outcome(kind="finished", label="finished with a report")
    if record.ending == "run":
        return Outcome(kind="finished", label="finished with a run")
    if record.ending == "errored":
        return Outcome(kind="errored", label="errored")
    if now - record.last_activity > idle:
        return Outcome(
            kind="abandoned", label=f"abandoned at {record.stage or 'start'}"
        )
    return Outcome(kind="active", label="active")
