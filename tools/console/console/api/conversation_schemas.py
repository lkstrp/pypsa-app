"""Response shapes of the session conversation."""

from __future__ import annotations

from datetime import datetime  # noqa: TC003
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field


class UserText(BaseModel):
    type: Literal["user_text"] = "user_text"
    text: str | None


class AssistantText(BaseModel):
    type: Literal["assistant_text"] = "assistant_text"
    text: str | None


class ToolCall(BaseModel):
    type: Literal["tool_call"] = "tool_call"
    call_id: str
    span_id: str | None
    name: str
    arguments: Any = None
    result: Any = None
    duration_ms: int | None = None
    error: str | None = None
    # `error` is None at metadata level, `failed` survives.
    failed: bool = False
    retry: bool = False
    children: list[Item] = Field(default_factory=list)


class ToolGroup(BaseModel):
    type: Literal["tool_group"] = "tool_group"
    name: str
    count: int
    total_ms: int
    errors: int
    calls: list[ToolCall]


class AnswerView(BaseModel):
    values: list[str]
    other_text: str | None = None
    unanswered: bool = False


class AskOptionView(BaseModel):
    value: str
    label: str
    detail: str | None = None


class AskQuestionView(BaseModel):
    id: str
    key: str
    prompt: str
    options: list[AskOptionView]
    default: str | None = None
    answer: AnswerView | None = None


class AskCard(BaseModel):
    type: Literal["ask_card"] = "ask_card"
    call_id: str
    questions: list[AskQuestionView]


class Event(BaseModel):
    type: Literal["event"] = "event"
    text: str | None


class ChartCard(BaseModel):
    type: Literal["chart_card"] = "chart_card"
    title: str
    form: str
    columns: list[str]
    rows: list[list[Any]]
    total: int


class ReportRef(BaseModel):
    type: Literal["report_ref"] = "report_ref"
    report_id: str
    name: str | None = None


class RunRef(BaseModel):
    type: Literal["run_ref"] = "run_ref"
    run_id: str
    name: str | None = None


class TurnFailure(BaseModel):
    type: Literal["turn_failure"] = "turn_failure"
    kind: Literal["budget", "error"]
    message: str | None


Item = Annotated[
    UserText
    | AssistantText
    | ToolCall
    | ToolGroup
    | AskCard
    | Event
    | ChartCard
    | ReportRef
    | RunRef
    | TurnFailure,
    Field(discriminator="type"),
]


class ConversationTurn(BaseModel):
    index: int
    trace_id: str
    message_id: str | None
    started_at: datetime
    duration_ms: int
    model_calls: int
    tool_calls: int
    tool_errors: int
    failed: bool
    prompt_kind: Literal["user", "answers", "event"] | None
    model: str | None
    items: list[Item]


class Conversation(BaseModel):
    session_id: str
    level: Literal["content", "metadata"]
    turns: list[ConversationTurn]


ToolCall.model_rebuild()
ToolGroup.model_rebuild()
