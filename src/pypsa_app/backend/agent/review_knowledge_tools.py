"""The `review_knowledge` family: the card readers of the bundle_review node."""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.toolsets import FunctionToolset

from knowledge import CarrierBook
from pypsa_app.backend.agent import (
    bundle_review_tools,
    effects,
    family,
    knowledge_tools,
)
from pypsa_app.backend.agent.deps import TurnDeps

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="review_knowledge")

# Gated like the review so the spawn tool stays on, tools hide via `_has_knowledge`.
available = bundle_review_tools.available

instructions = family.instructions(toolset, available)


async def _has_knowledge(
    ctx: RunContext[TurnDeps], tool_def: ToolDefinition
) -> ToolDefinition | None:
    """Show the card readers only when the turn has a knowledge handle."""
    return tool_def if ctx.deps.knowledge is not None else None


@effects.tool(toolset, touches=frozenset(), prepare=_has_knowledge)
async def get_topic_approach(
    ctx: RunContext[TurnDeps], topic_id: str
) -> dict[str, Any]:
    """Read how the model answers one topic, by id."""
    return await knowledge_tools.get_topic_approach_impl(ctx.deps, topic_id)


@effects.tool(toolset, touches=frozenset(), prepare=_has_knowledge)
async def get_carrier(
    ctx: RunContext[TurnDeps], carrier_id: str, book: CarrierBook | None = None
) -> dict[str, Any]:
    """Fetch one carrier by id."""
    return await knowledge_tools.get_carrier_impl(ctx.deps, carrier_id, book)


@effects.tool(toolset, touches=frozenset(), prepare=_has_knowledge)
async def get_method(ctx: RunContext[TurnDeps], method_id: str) -> dict[str, Any]:
    """Fetch one analysis method's spec by id."""
    return await knowledge_tools.get_method_impl(ctx.deps, method_id)
