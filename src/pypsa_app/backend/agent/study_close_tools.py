"""The `study_close` family: close the study over a settled run."""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import calls, effects, family
from pypsa_app.backend.agent.calls import CallError
from pypsa_app.backend.agent.deps import Gate, TurnDeps
from pypsa_app.backend.services.study.close import close_study_for_run

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="study_close")


available: Gate = lambda _deps: True  # noqa: E731


instructions = family.instructions(toolset, available)


@effects.tool(toolset, touches=frozenset({"session", "study"}))
async def close_study(ctx: RunContext[TurnDeps], run_id: str) -> dict[str, Any]:
    """End the study over a run that settled pass, once its solved network is ready.

    The network must be a ready record. A refusal names what is missing: fix it
    and call again. Once closed, the next study opens fresh.
    """
    try:
        await calls.call(
            ctx.deps,
            lambda db, access: close_study_for_run(
                db,
                access,
                calls.session_of(db, ctx.deps),
                calls.uuid_arg(run_id, "run_id"),
            ),
            action="close_study",
        )
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    return {"closed": True, "run_id": run_id}
