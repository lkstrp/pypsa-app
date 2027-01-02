"""The assistant's tool families, each behind its own `available` gate.

Every family module exports `toolset`, `available` and `instructions`, and
`FAMILIES` lists them.
"""

from collections.abc import Callable
from types import ModuleType

from pydantic_ai import RunContext
from pydantic_ai.tools import ToolDefinition

from pypsa_app.backend.agent import (
    backends_tools,
    bundle_review_tools,
    charts_tools,
    diagnosis_tools,
    documents_tools,
    exec_tools,
    feedback_tools,
    katalog_tools,
    knowledge_tools,
    networks_tools,
    policy_tools,
    review_knowledge_tools,
    runs_tools,
    stage_tools,
    study_bundle_tools,
    study_change_tools,
    study_close_tools,
    study_specs_tools,
)
from pypsa_app.backend.agent.deps import Gate, TurnDeps
from pypsa_app.backend.agent.instructions import (
    backends_instructions,
    model_context_instructions,
    monitor_instructions,
    networks_instructions,
    project_instructions,
    view_instructions,
)

FAMILIES: tuple[ModuleType, ...] = (
    exec_tools,
    runs_tools,
    documents_tools,
    charts_tools,
    networks_tools,
    stage_tools,
    knowledge_tools,
    katalog_tools,
    policy_tools,
    backends_tools,
    study_specs_tools,
    study_bundle_tools,
    study_change_tools,
    study_close_tools,
    feedback_tools,
    diagnosis_tools,
    bundle_review_tools,
    review_knowledge_tools,
)


# Stable parts first so the prompt prefix caches, then what varies by session and turn.
SHARED_INSTRUCTIONS: list[Callable[[RunContext[TurnDeps]], str | None]] = [
    knowledge_tools.index_instructions,
    model_context_instructions,
    project_instructions,
    backends_instructions,
    networks_instructions,
    monitor_instructions,
    view_instructions,
]


def gate(
    available: Gate,
) -> Callable[[RunContext[TurnDeps], ToolDefinition], bool]:
    """Build a toolset filter showing the tools while `available` holds for the turn."""

    def visible(ctx: RunContext[TurnDeps], tool_def: ToolDefinition) -> bool:
        del tool_def
        return available(ctx.deps)

    return visible
