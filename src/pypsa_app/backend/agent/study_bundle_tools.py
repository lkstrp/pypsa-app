"""The `study_bundle` family: write the study's bundle and submit it."""

from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import calls, effects, exec_tools, family
from pypsa_app.backend.agent.calls import CallError
from pypsa_app.backend.agent.deps import Gate, TurnDeps, halt_turn
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.schemas.study import Bundle
from pypsa_app.backend.services.assistant import turn_actions
from pypsa_app.backend.services.assistant.turn_sink import MonitorsChanged
from pypsa_app.backend.services.study import edit

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="study_bundle")


available: Gate = lambda _deps: True  # noqa: E731


_family_instructions = family.instructions(toolset, available)


def instructions(ctx: RunContext[TurnDeps]) -> str | None:
    """Return the family text, plus how to use the review tool while it is offered."""
    text = _family_instructions(ctx)
    if text is not None and exec_tools.available(ctx.deps):
        return f"{text}\n\n{TREE.render('bundle-review')}"
    return text


@effects.tool(toolset, touches=frozenset({"study"}))
async def write_bundle(ctx: RunContext[TurnDeps], bundle: Bundle) -> dict[str, Any]:
    """Write the whole bundle the study will run, replacing any earlier draft.

    Returns a verdict of pass/warn/fail/skip/unchecked findings. Any [FAIL] finding must
    be fixed before moving on. The draft persists even when the verdict fails,
    so fix it with a follow-up write_bundle of the whole bundle.
    """
    return await calls.result(
        ctx.deps,
        calls.call(
            ctx.deps,
            lambda db, access: edit.write_bundle(
                db, access, calls.session_of(db, ctx.deps), bundle
            ),
            action="write_bundle",
        ),
    )


@effects.tool(
    toolset,
    touches=frozenset({"runs", "session", "project-contents", "study"}),
)
async def submit_bundle(
    ctx: RunContext[TurnDeps], backend: str | None = None
) -> dict[str, Any]:
    """Submit the study's written bundle for execution as a run.

    The model and every input come from the study. `backend` is a name from
    the backends listed in the context, and the default is used when it is left
    out. The bundle must already pass every check, or this call fails. A 422
    lists exactly what is still rejected, so fix it and call again. On success,
    report the run to the user and end the turn. The session resumes
    automatically once the run settles, with the verdict already applied, so
    never poll it.
    """
    try:
        await calls.save_changes(ctx.deps)
        submitted = await calls.acall(
            ctx.deps,
            lambda db, access: turn_actions.submit_session_bundle(
                db,
                access,
                calls.session_of(db, ctx.deps),
                backend=backend,
                require_review=exec_tools.available(ctx.deps),
            ),
            action="submit_bundle",
        )
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    await ctx.deps.events.put(MonitorsChanged())
    ctx.deps.turn_changes.note_run(submitted.run_id)
    body = submitted.model_dump(mode="json")
    halt_turn(ctx.deps, f"run {body['name']}")
    return body
