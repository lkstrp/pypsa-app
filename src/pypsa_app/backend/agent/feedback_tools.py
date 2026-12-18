"""The feedback family: the assistant drafts a report, only the user sends it."""

import json
import uuid
from typing import Any, Literal

from pydantic_ai import ModelRetry, RunContext
from pydantic_ai.messages import (
    ModelRequest,
    ModelResponse,
    RetryPromptPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import effects, family
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.schemas.agent import FeedbackDraftPart
from pypsa_app.backend.schemas.feedback import (
    COMMENT_MAX,
    TOOL_CALLS_MAX,
    FeedbackAssistantContext,
    FeedbackToolCall,
)
from pypsa_app.backend.services.assistant.turn_sink import NewPart

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="feedback")


def available(deps: TurnDeps) -> bool:
    """Offer drafting only where feedback is enabled."""
    return deps.feedback_enabled


instructions = family.instructions(toolset, available)


def _error_of(content: object) -> str | None:
    """Return the `error` a tool result carries, else None."""
    if isinstance(content, dict) and "error" in content:
        error = content["error"]
        return error if isinstance(error, str) else json.dumps(error, default=str)
    return None


def _tool_calls(
    messages: list[ModelRequest | ModelResponse], ids: list[str]
) -> list[FeedbackToolCall]:
    """Resolve the call ids against the history, raising for unknown or too many ids."""
    calls: dict[str, ToolCallPart] = {}
    errors: dict[str, str | None] = {}
    for message in messages:
        for part in message.parts:
            if isinstance(part, ToolCallPart):
                calls[part.tool_call_id] = part
            elif isinstance(part, ToolReturnPart):
                errors[part.tool_call_id] = _error_of(part.content)
            elif isinstance(part, RetryPromptPart) and part.tool_call_id:
                content = part.content
                errors[part.tool_call_id] = (
                    content
                    if isinstance(content, str)
                    else json.dumps(content, default=str)
                )
    missing = [i for i in ids if i not in calls]
    if missing:
        msg = f"No tool call with id {', '.join(missing)} in this conversation."
        raise ModelRetry(msg)
    if len(ids) > TOOL_CALLS_MAX:
        msg = f"Name at most {TOOL_CALLS_MAX} tool calls, not {len(ids)}."
        raise ModelRetry(msg)
    return [
        FeedbackToolCall(
            name=calls[i].tool_name,
            args=json.dumps(calls[i].args_as_dict(), default=str),
            error=errors.get(i),
        )
        for i in ids
    ]


@effects.tool(toolset, touches=frozenset())
async def draft_feedback(
    ctx: RunContext[TurnDeps],
    kind: Literal["bug", "idea", "other"],
    comment: str,
    tool_call_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Draft a feedback report as a card in the thread. It never sends anything.

    Only the user can send the card. `comment` is the report text, at most 4000
    characters. `tool_call_ids` names the failing or relevant tool calls of this
    conversation, by their call ids.
    """
    if not comment.strip():
        msg = "The comment is empty."
        raise ModelRetry(msg)
    if len(comment) > COMMENT_MAX:
        msg = f"The comment is {len(comment)} characters; keep it within {COMMENT_MAX}."
        raise ModelRetry(msg)
    tool_calls = _tool_calls(ctx.messages, tool_call_ids or [])
    part = FeedbackDraftPart(
        type="feedback-draft",
        id=uuid.uuid4().hex,
        kind=kind,
        comment=comment,
        context=FeedbackAssistantContext(
            message_id=ctx.deps.message_id, tool_calls=tool_calls
        ),
    )
    await ctx.deps.events.put(NewPart(part))
    return {
        "drafted": True,
        "kind": kind,
        "note": (
            "The card is shown; only the user can send it. "
            "Do not offer again for this problem this session."
        ),
    }
