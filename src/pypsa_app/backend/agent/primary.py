"""The assistant's tool families, each behind its own `available` gate.

Every family module exports `toolset`, `available` and `instructions`, and
`FAMILIES` lists them.
"""

from collections.abc import Callable
from types import ModuleType

from pydantic_ai import RunContext
from pydantic_ai.capabilities import Hooks
from pydantic_ai.tools import ToolDefinition

from pypsa_app.backend.agent import (
    backends_tools,
    charts_tools,
    exec_tools,
    feedback_tools,
    knowledge_tools,
    networks_tools,
    policy_tools,
    reports_tools,
    runs_tools,
    skills_tools,
    stage_tools,
    study_tools,
    subagents,
)
from pypsa_app.backend.agent import (
    bundle_reviewer as _bundle_reviewer,  # noqa: F401 registers the subagent
)
from pypsa_app.backend.agent import (
    diagnostician as _diagnostician,  # noqa: F401 registers the subagent
)
from pypsa_app.backend.agent.deps import Gate, TurnDeps
from pypsa_app.backend.agent.instructions import (
    backends_instructions,
    halt_instructions,
    model_context_instructions,
    monitor_instructions,
    project_instructions,
    skill_instructions,
    study_instructions,
    view_instructions,
)

FAMILIES: tuple[ModuleType, ...] = (
    exec_tools,
    runs_tools,
    reports_tools,
    charts_tools,
    networks_tools,
    stage_tools,
    knowledge_tools,
    policy_tools,
    backends_tools,
    study_tools,
    skills_tools,
    feedback_tools,
    subagents,
)


# Stable parts first so the prompt prefix caches, then what varies by session and turn.
SHARED_INSTRUCTIONS: list[Callable[[RunContext[TurnDeps]], str | None]] = [
    knowledge_tools.index_instructions,
    model_context_instructions,
    skill_instructions,
    project_instructions,
    study_instructions,
    backends_instructions,
    monitor_instructions,
    view_instructions,
    halt_instructions,
]


def gate(
    available: Gate,
) -> Callable[[RunContext[TurnDeps], ToolDefinition], bool]:
    """Build a toolset filter showing the tools while `available` holds for the turn."""

    def visible(ctx: RunContext[TurnDeps], tool_def: ToolDefinition) -> bool:
        del tool_def
        return available(ctx.deps)

    return visible


def not_halted(ctx: RunContext[TurnDeps], tool_def: ToolDefinition) -> bool:
    """Return False once a tool has halted the turn, which strips every tool."""
    del tool_def
    return ctx.deps.halt is None


hooks: Hooks[TurnDeps] = Hooks()


@hooks.on.prepare_output_tools
async def offer_ask(
    ctx: RunContext[TurnDeps], tool_defs: list[ToolDefinition]
) -> list[ToolDefinition]:
    """`ask` shows in every project chat while the turn is not halted."""
    if ctx.deps.halt is None:
        return tool_defs
    return [t for t in tool_defs if t.name != "ask"]
