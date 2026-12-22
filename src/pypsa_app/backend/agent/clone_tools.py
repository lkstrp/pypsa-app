"""The clone family, hidden once a project's source came from its template."""

from datetime import UTC, datetime
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import calls, effects, family
from pypsa_app.backend.agent.calls import CallError, CallRefusal
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.errors import ErrorCode
from pypsa_app.backend.schemas.turn import ArmedMonitor, MonitorContext
from pypsa_app.backend.services.assistant import turn_actions
from pypsa_app.backend.services.assistant.monitors import WORKFLOW_CLONE_NAME
from pypsa_app.backend.services.assistant.turn_sink import MonitorsChanged

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="clone")


def available(deps: TurnDeps) -> bool:
    """Offer the clone unless the project's template already filled its source."""
    return deps.project.source_state != "filled"


_family_instructions = family.instructions(toolset, available)


def instructions(ctx: RunContext[TurnDeps]) -> str | None:
    """Return the family's text, for an unfilled project one that limits the clone."""
    if ctx.deps.project.source_state == "unfilled":
        return TREE.render("clone-other-source")
    return _family_instructions(ctx)


@effects.tool(toolset, touches=frozenset({"workflow", "session"}))
async def clone_workflow(
    ctx: RunContext[TurnDeps],
    model: str | None = None,
    url: str | None = None,
    ref: str | None = None,
) -> dict[str, Any]:
    """Clone a workflow into the project directory.

    Pass model for a registry model id, or url for an http(s) git URL, never both.
    Omit both for the project's own model, or the default model on a project that
    has none yet. ref overrides the checkout's branch or commit. The first clone may
    change the project's model; after that it is fixed and a different one is refused.
    """
    if model is not None and url is not None:
        return {"error": "pass model or url, not both"}
    workflow = model or url
    try:
        cloned = await calls.acall(
            ctx.deps,
            lambda db, access: turn_actions.clone_session_workflow(
                db, access, calls.session_of(db, ctx.deps), workflow=workflow, ref=ref
            ),
            action="clone_workflow",
        )
    except CallRefusal as e:
        if e.code == ErrorCode.WORKFLOW_READY:
            return {"status": "ready"}
        return await calls.error_result(ctx.deps, e)
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    # The request detached an unfilled project from its template.
    ctx.deps.project = ctx.deps.project.model_copy(update={"source_state": None})
    await ctx.deps.events.put(MonitorsChanged())
    body = cloned.model_dump(mode="json")
    # The turn's monitor snapshot predates this dispatch, so record it for the gate.
    if ctx.deps.monitors is None:
        ctx.deps.monitors = MonitorContext()
    ctx.deps.monitors.armed.append(
        ArmedMonitor(
            id=str(body["monitor_id"]),
            kind="clone",
            subject_id=str(ctx.deps.project_id),
            name=WORKFLOW_CLONE_NAME,
            started_at=datetime.now(tz=UTC).isoformat(),
        )
    )
    return body
