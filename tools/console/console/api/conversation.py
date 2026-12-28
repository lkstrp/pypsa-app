"""Build a session's conversation from its spans alone."""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any, Literal

from console.api.conversation_schemas import (
    AnswerView,
    AskCard,
    AskOptionView,
    AskQuestionView,
    AssistantText,
    ChartCard,
    Conversation,
    ConversationTurn,
    Event,
    Item,
    ReportRef,
    RunRef,
    ToolCall,
    ToolGroup,
    TurnFailure,
    UserText,
)
from console.store.spans import ATTR_MESSAGE_ID, SpanRecord

_ATTR_PROMPT_KIND = "pypsa_app.prompt_kind"
_ATTR_ANSWERS = "pypsa_app.answers"
_ATTR_OWN_WORDS = "pypsa_app.own_words"
_ATTR_FAILURE_KIND = "pypsa_app.failure_kind"
_ATTR_CALL_ID = "gen_ai.tool.call.id"
_ATTR_ARGUMENTS = "gen_ai.tool.call.arguments"
_ATTR_RESULT = "gen_ai.tool.call.result"
_ATTR_INPUT = "gen_ai.input.messages"
_ATTR_OUTPUT = "gen_ai.output.messages"
_ERROR = 2
_RETRY_SUFFIX = "Fix the errors and try again."
_GROUP_OVER = 3
_CHART_TOOLS = ("create_chart", "adjust_chart")
_REPORT_TOOLS = ("save_document", "edit_report", "create_report")
_RUN_TOOLS = ("submit_bundle", "run_config", "close_study")


def build_conversation(session_id: str, spans: list[SpanRecord]) -> Conversation:
    ordered = sorted(spans, key=lambda s: s.start_ns)
    by_trace: dict[str, list[SpanRecord]] = defaultdict(list)
    for span in ordered:
        by_trace[span.trace_id].append(span)
    turn_spans = [s for s in ordered if s.name == "turn"]
    metadata = _is_metadata(turn_spans, by_trace)
    turns: list[ConversationTurn] = []
    for index, turn in enumerate(turn_spans):
        following = turn_spans[index + 1] if index + 1 < len(turn_spans) else None
        answers = _answers_after(following)
        turns.append(
            _build_turn(
                index, turn, by_trace[turn.trace_id], answers, metadata=metadata
            )
        )
    return Conversation(
        session_id=session_id,
        level="metadata" if metadata else "content",
        turns=turns,
    )


class MalformedSpanError(ValueError):
    """A span attribute is not the JSON shape the app sends."""

    def __init__(self, span: SpanRecord, key: str) -> None:
        super().__init__(f"span {span.span_id} has a malformed {key}")


def messages_of(span: SpanRecord, key: str) -> list[dict[str, Any]]:
    """Return the span's message list under `key`, empty when absent."""
    messages = parse_json(span.attributes.get(key)) or []
    if not isinstance(messages, list) or not all(
        isinstance(m, dict) and _parts_well_formed(m.get("parts", [])) for m in messages
    ):
        raise MalformedSpanError(span, key)
    return messages


def _parts_well_formed(parts: Any) -> bool:
    return isinstance(parts, list) and all(isinstance(p, dict) for p in parts)


def _is_metadata(
    turn_spans: list[SpanRecord], by_trace: dict[str, list[SpanRecord]]
) -> bool:
    seen_text = seen_content = False
    for turn in turn_spans:
        for span in by_trace[turn.trace_id]:
            if not is_chat(span):
                continue
            for key in (_ATTR_INPUT, _ATTR_OUTPUT):
                for message in messages_of(span, key):
                    for part in message.get("parts", []):
                        if part.get("type") == "text":
                            seen_text = True
                            seen_content = seen_content or "content" in part
    return seen_text and not seen_content


def parse_json(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def is_chat(span: SpanRecord) -> bool:
    return span.name == "chat" or span.name.startswith("chat ")


def _is_tool(span: SpanRecord) -> bool:
    return span.name.startswith("execute_tool")


def _is_role(span: SpanRecord) -> bool:
    return span.name.startswith(("node:", "subagent:"))


def _answers(turn: SpanRecord) -> dict[str, dict[str, Any]] | None:
    raw = turn.attributes.get(_ATTR_ANSWERS)
    try:
        if isinstance(raw, str):
            raw = json.loads(raw)
        if not raw:
            return None
        return {a["key"]: a for a in raw}
    except (ValueError, TypeError, KeyError) as error:
        raise MalformedSpanError(turn, _ATTR_ANSWERS) from error


def _answers_after(following: SpanRecord | None) -> dict[str, dict[str, Any]] | None:
    """Return the answers the next turn gave a turn's ask cards, None if unknown.

    No next turn yet means a card still waits. A next user or answers turn
    without a question's key left it unanswered, so it maps to an empty dict.
    Without a prompt kind (metadata level, older app builds) nothing is known.
    """
    if following is None:
        return None
    found = _answers(following)
    if found is not None:
        return found
    kind = following.attributes.get(_ATTR_PROMPT_KIND)
    return {} if kind in ("user", "answers") else None


def _duration_ms(span: SpanRecord) -> int:
    return round((span.end_ns - span.start_ns) / 1_000_000)


class _Trace:
    """One turn's spans, indexed for tree walks."""

    def __init__(self, spans: list[SpanRecord], *, metadata: bool) -> None:
        self.metadata = metadata
        self.children: dict[str, list[SpanRecord]] = defaultdict(list)
        for span in spans:
            if span.parent_span_id:
                self.children[span.parent_span_id].append(span)
        self.tools = {
            str(s.attributes[_ATTR_CALL_ID]): s
            for s in spans
            if _is_tool(s) and _ATTR_CALL_ID in s.attributes
        }

    def run_spans(self, root: SpanRecord) -> list[SpanRecord]:
        """Descendants of `root` outside any nested role span, in start order."""
        found: list[SpanRecord] = []
        stack = list(self.children[root.span_id])
        while stack:
            span = stack.pop()
            found.append(span)
            if not _is_role(span):
                stack.extend(self.children[span.span_id])
        return sorted(found, key=lambda s: s.start_ns)


def _build_turn(
    index: int,
    turn: SpanRecord,
    spans: list[SpanRecord],
    answers: dict[str, dict[str, Any]] | None,
    *,
    metadata: bool,
) -> ConversationTurn:
    trace = _Trace(spans, metadata=metadata)
    kind = turn.attributes.get(_ATTR_PROMPT_KIND)
    # An answers turn's prompt is the answers in prose; the own words are the user's.
    own_words = turn.attributes[_ATTR_OWN_WORDS] if _answers(turn) else None
    items = _run_items(trace, turn, kind, own_words=own_words, answers=answers)
    # A subagent's own stop is caught and salvaged, so only the main run counts.
    failure = _failure(turn, trace.run_spans(turn))
    if failure:
        items.append(
            TurnFailure(kind=failure[0], message=None if metadata else failure[1])
        )
    chats = [s for s in spans if is_chat(s)]
    tools = [s for s in spans if _is_tool(s)]
    model = next(
        (
            c.attributes.get("gen_ai.response.model")
            or c.attributes.get("gen_ai.request.model")
            for c in chats
        ),
        None,
    )
    return ConversationTurn(
        index=index,
        trace_id=turn.trace_id,
        message_id=turn.message_id or turn.attributes.get(ATTR_MESSAGE_ID),
        started_at=datetime.fromtimestamp(turn.start_ns / 1e9, tz=UTC),
        duration_ms=_duration_ms(turn),
        model_calls=len(chats),
        tool_calls=len(tools),
        tool_errors=sum(_tool_outcome(t, metadata=metadata)[0] for t in tools),
        failed=failure is not None,
        prompt_kind=kind if kind in ("user", "answers", "event") else None,
        model=model,
        items=_group(items),
    )


def _failure(
    turn: SpanRecord, spans: list[SpanRecord]
) -> tuple[Literal["budget", "error"], str] | None:
    message = turn.status_message or next(
        (
            s.status_message
            for s in spans
            if s.status_code == _ERROR and s.status_message
        ),
        None,
    )
    if message is None:
        errored = any(
            s.status_code == _ERROR and not _is_tool(s) for s in [turn, *spans]
        )
        return ("error", "") if errored else None
    budget = turn.attributes.get(_ATTR_FAILURE_KIND) == "budget"
    return ("budget" if budget else "error", message)


def _run_items(
    trace: _Trace,
    root: SpanRecord,
    prompt_kind: str | None,
    *,
    own_words: str | None,
    answers: dict[str, dict[str, Any]] | None,
) -> list[Item]:
    """Items of the run under `root` (a turn or a role span), chat by chat."""
    items: list[Item] = []
    previous_input: dict[str, int] = {}
    first = True
    for span in trace.run_spans(root):
        if not is_chat(span):
            continue
        messages_in = messages_of(span, _ATTR_INPUT)
        messages_out = messages_of(span, _ATTR_OUTPUT)
        parent = span.parent_span_id or ""
        if parent in previous_input:
            fresh = messages_in[previous_input[parent] + 1 :]
            is_prompt = False
        else:
            last_model = max(
                (i for i, m in enumerate(messages_in) if m.get("role") == "assistant"),
                default=-1,
            )
            fresh = messages_in[last_model + 1 :]
            is_prompt = first and root.name == "turn"
            if is_prompt:
                fresh = _prompt_only(fresh)
        previous_input[parent] = len(messages_in)
        first = False
        for message in fresh:
            items.extend(
                _input_items(
                    message,
                    trace,
                    is_prompt=is_prompt,
                    prompt_kind=prompt_kind,
                    own_words=own_words,
                )
            )
        for message in messages_out:
            items.extend(_output_items(message, trace, answers))
    return items


def _prompt_only(fresh: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep the turn's prompt alone, its last user text part.

    The history replays a failed turn's prompt as user text just ahead of it.
    """
    texts = [
        part
        for message in fresh
        if message.get("role") == "user"
        for part in message.get("parts", [])
        if part.get("type") == "text"
    ]
    return [{"role": "user", "parts": texts[-1:]}]


def _text(part: dict[str, Any], trace: _Trace) -> str | None:
    return None if trace.metadata else part.get("content")


def _input_items(
    message: dict[str, Any],
    trace: _Trace,
    *,
    is_prompt: bool,
    prompt_kind: str | None,
    own_words: str | None,
) -> list[Item]:
    items: list[Item] = []
    if message.get("role") != "user":
        return items
    for part in message.get("parts", []):
        if part.get("type") != "text":
            continue
        text = _text(part, trace)
        if is_prompt and prompt_kind == "event":
            items.append(Event(text=text))
        elif is_prompt and own_words is not None:
            if own_words.strip():
                items.append(UserText(text=own_words))
        else:
            items.append(UserText(text=text))
    return items


def _output_items(
    message: dict[str, Any],
    trace: _Trace,
    answers: dict[str, dict[str, Any]] | None,
) -> list[Item]:
    items: list[Item] = []
    for part in message.get("parts", []):
        if part.get("type") == "text":
            items.append(AssistantText(text=_text(part, trace)))
        elif part.get("type") == "tool_call":
            items.extend(_tool_items(part, trace, answers))
    return items


def _tool_outcome(span: SpanRecord, *, metadata: bool) -> tuple[bool, bool, str | None]:
    """`(failed, retry, error text)` of one `execute_tool` span."""
    result = parse_json(span.attributes.get(_ATTR_RESULT))
    errored = span.status_code == _ERROR
    retry = (isinstance(result, str) and result.rstrip().endswith(_RETRY_SUFFIX)) or (
        result is None and errored and not span.status_message
    )
    text: str | None = None
    if isinstance(result, dict) and "error" in result:
        error = result["error"]
        text = error if isinstance(error, str) else json.dumps(error)
    elif errored or retry:
        text = span.status_message or (result if isinstance(result, str) else None)
    failed = errored or text is not None or retry
    return failed, retry, None if metadata else text


def _tool_items(
    part: dict[str, Any],
    trace: _Trace,
    answers: dict[str, dict[str, Any]] | None,
) -> list[Item]:
    call_id = str(part.get("id", ""))
    name = str(part.get("name", ""))
    span = trace.tools.get(call_id)
    metadata = trace.metadata
    arguments = result = None
    failed = retry = False
    error = None
    if not metadata:
        arguments = parse_json(span.attributes.get(_ATTR_ARGUMENTS)) if span else None
        if arguments is None:
            arguments = part.get("arguments")
        result = parse_json(span.attributes.get(_ATTR_RESULT)) if span else None
    if span:
        failed, retry, error = _tool_outcome(span, metadata=metadata)
    children: list[Item] = []
    if span:
        for role in trace.children[span.span_id]:
            if _is_role(role):
                children.extend(
                    _group(_run_items(trace, role, None, own_words=None, answers=None))
                )
    call = ToolCall(
        call_id=call_id,
        span_id=span.span_id if span else None,
        name=name,
        arguments=arguments,
        result=result,
        duration_ms=_duration_ms(span) if span else None,
        error=error,
        failed=failed,
        retry=retry,
        children=children,
    )
    if metadata or failed:
        return [call]
    if name == "ask":
        card = _ask_card(call_id, arguments, result, answers)
        return [card] if card else [call]
    items: list[Item] = [call]
    card = _result_card(name, result)
    if card:
        items.append(card)
    return items


def _ask_card(
    call_id: str,
    arguments: Any,
    result: Any,
    answers: dict[str, dict[str, Any]] | None,
) -> AskCard | None:
    questions: Any = None
    if isinstance(result, dict):
        questions = result.get("questions")
    if questions is None:
        questions = (
            arguments.get("questions") if isinstance(arguments, dict) else arguments
        )
    if not isinstance(questions, list):
        return None
    views = []
    for q in questions:
        key = str(q.get("key", ""))
        options, default = _options(q)
        views.append(
            AskQuestionView(
                id=str(q.get("id", key)),
                key=key,
                prompt=str(q.get("question", "")),
                options=options,
                default=default,
                answer=None if answers is None else _answer(answers.get(key)),
            )
        )
    return AskCard(call_id=call_id, questions=views)


def _options(question: dict[str, Any]) -> tuple[list[AskOptionView], str | None]:
    """Return the options and default, read from the presets of a number question."""
    if question.get("kind") == "number":
        unit = question.get("unit")
        presets = question.get("presets") or []
        options = [
            AskOptionView(
                value=_number(p["value"]),
                label=f"{_number(p['value'])} {unit}" if unit else _number(p["value"]),
                detail=p.get("tag"),
            )
            for p in presets
        ]
        default = next((_number(p["value"]) for p in presets if p.get("default")), None)
        return options, default
    raw = question.get("options") or []
    options = [
        AskOptionView(
            value=str(o["value"]),
            label=str(o.get("label", o["value"])),
            detail=o.get("detail"),
        )
        for o in raw
    ]
    default = next((str(o["value"]) for o in raw if o.get("default")), None)
    return options, default


def _number(value: Any) -> str:
    """Return a preset value as text, a whole float without its `.0`."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _answer(raw: dict[str, Any] | None) -> AnswerView:
    if raw is None:
        return AnswerView(values=[], unanswered=True)
    values = [str(v) for v in raw.get("values") or []]
    other = None
    if raw.get("other") and values:
        other = values.pop()
    return AnswerView(
        values=values, other_text=other, unanswered=not values and other is None
    )


def _result_card(name: str, result: Any) -> Item | None:
    if not isinstance(result, dict):
        return None
    if name in _CHART_TOOLS:
        sample = (result.get("lint") or {}).get("sample") or {}
        definition = result.get("definition") or {}
        rows = list(sample.get("rows") or [])
        return ChartCard(
            title=str(result.get("title", "")),
            form=str(definition.get("form", "")),
            columns=[str(c) for c in sample.get("columns") or []],
            rows=rows,
            total=int(sample.get("total", len(rows))),
        )
    if (
        name in _REPORT_TOOLS
        and result.get("kind") == "report"
        and result.get("document_id")
    ):
        return ReportRef(report_id=str(result["document_id"]), name=result.get("name"))
    if name in _RUN_TOOLS and (result.get("run_id") or result.get("id")):
        return RunRef(
            run_id=str(result.get("run_id") or result["id"]), name=result.get("name")
        )
    return None


def _group(items: list[Item]) -> list[Item]:
    """Collapse runs of more than `_GROUP_OVER` same-name calls."""
    out: list[Item] = []
    i = 0
    while i < len(items):
        item = items[i]
        if not isinstance(item, ToolCall):
            out.append(item)
            i += 1
            continue
        run: list[ToolCall] = []
        j = i
        while j < len(items):
            nxt = items[j]
            if not isinstance(nxt, ToolCall) or nxt.name != item.name:
                break
            run.append(nxt)
            j += 1
        if len(run) > _GROUP_OVER:
            out.append(
                ToolGroup(
                    name=item.name,
                    count=len(run),
                    total_ms=sum(c.duration_ms or 0 for c in run),
                    errors=sum(c.failed for c in run),
                    calls=run,
                )
            )
        else:
            out.extend(run)
        i = j
    return out
