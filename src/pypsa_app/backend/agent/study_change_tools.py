"""The `study_change` family: the edits the study found already in the checkout."""

from typing import TYPE_CHECKING, Any

from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import calls, effects, family
from pypsa_app.backend.agent.calls import CallError
from pypsa_app.backend.agent.deps import Gate, TurnDeps
from pypsa_app.backend.agent.output import capped
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.services.study.leftovers import revert_leftovers
from pypsa_app.backend.services.study.lifecycle import open_study_of

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.access.policy import Access

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="study_change")

# The paths a prompt names at most, so a rewritten checkout cannot flood it.
MAX_LISTED = 50


available: Gate = lambda _deps: True  # noqa: E731


_family_instructions = family.instructions(toolset, available)


def _leftover_text(paths: list[str] | None) -> str:
    if paths is None:
        return TREE.render("leftovers-unchecked")
    if not paths:
        return TREE.render("leftovers-none")
    # Quoted, so a line break in a file name cannot start a line of its own.
    shown = capped(paths, MAX_LISTED, noun="paths")
    listed = "\n".join(f"- {path!r}" for path in shown.rows)
    if shown.hidden:
        listed += f"\n- and {shown.hidden} more"
    return TREE.render("leftovers", count=str(shown.total), list=listed)


def instructions(ctx: RunContext[TurnDeps]) -> str | None:
    """Return the family text, then the leftover edits the study recorded."""
    text = _family_instructions(ctx)
    leftovers = ctx.deps.project.leftovers
    if text is None or leftovers is None:
        return text
    return f"{text}\n\n{_leftover_text(leftovers.paths)}"


@effects.tool(toolset, touches=frozenset({"workdir"}))
async def revert_workflow_edits(
    ctx: RunContext[TurnDeps], paths: list[str]
) -> dict[str, Any]:
    """Put leftover edits back to the project's original version, new files removed.

    Takes paths from the leftover list only, and only once the user chose to
    revert. An empty list records that the user keeps what is left. Returns how
    many were restored, which could not be, how many recorded paths remain after
    the last one given, and the next of them to revert.
    """

    def revert(db: "Session", access: "Access") -> tuple[int, list[str], list[str]]:
        session = calls.session_of(db, ctx.deps)
        restored = revert_leftovers(
            db, access, session, paths, turn_id=ctx.deps.message_id
        )
        study = open_study_of(db, session.id)
        recorded = (study.leftover_edits if study else None) or []
        # Kept paths stay recorded, so offering earlier ones again would never end
        # the loop.
        after = max(paths, default="")
        left = [p for p in recorded if p > after]
        return restored.restored, restored.kept, left

    try:
        await calls.save_changes(ctx.deps)
        restored, kept, left = await calls.call(
            ctx.deps, revert, action="revert_workflow_edits"
        )
    except CallError as e:
        return await calls.error_result(ctx.deps, e)
    ctx.deps.turn_changes.note_leftovers(set(paths) - set(kept))
    return {
        "restored": restored,
        "kept": kept,
        "remaining": len(left),
        "next": capped(left, MAX_LISTED, noun="paths").rows,
    }
