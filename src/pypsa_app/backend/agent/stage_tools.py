"""The stage family: opening surfaces in the user's main or side group."""

from typing import Any, Literal

from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import calls, effects, family
from pypsa_app.backend.agent.calls import CallError
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.schemas.address import Address
from pypsa_app.backend.schemas.agent import LayoutPart
from pypsa_app.backend.services.assistant.stage import (
    ITEM_KINDS,
    Shown,
    StageError,
    StagePlan,
    compare_of,
    resolve_shown,
)

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="stage")

# Barriers deliver the plan snapshots in call order, so an older one never lands last.


def available(deps: TurnDeps) -> bool:
    """Show the stage tools when the message carried a view context.

    An empty stage counts as sent; no view context hides them.
    """
    return deps.view_line is not None


instructions = family.instructions(toolset, available)


def _plan(deps: TurnDeps) -> StagePlan:
    if deps.stage_plan is None:
        deps.stage_plan = StagePlan(deps.stage)
    return deps.stage_plan


def _result(plan: StagePlan) -> dict[str, Any]:
    """Return the plan so far, which `ref_parts` turns into the one layout part.

    `lines` is for the model alone, the part leaves it out.
    """
    part: LayoutPart = plan.part()
    return {**part.model_dump(mode="json", exclude={"type"}), "lines": [*plan.lines]}


def _unversioned(text: str) -> str:
    """Drop the version of a chart or table address, as the create tools pin one."""
    if text.partition(":")[0] not in ITEM_KINDS or "@" not in text:
        return text
    return Address.parse(text).surface


async def _resolve(deps: TurnDeps, texts: list[str]) -> dict[str, Shown]:
    return await calls.call(
        deps,
        lambda db, access: {
            t: resolve_shown(db, access, _unversioned(t)) for t in texts
        },
        action="resolve_surface",
        write=False,
    )


@effects.tool(toolset, touches=frozenset(), part=LayoutPart, sequential=True)
async def show_on_stage(
    ctx: RunContext[TurnDeps],
    surface: str,
    slot: Literal["main", "side"] = "main",
    compare_with: str | None = None,
) -> dict[str, Any]:
    """Show a report, chart, table, run, network, file or other surface on the stage.

    `surface` is `kind:id`, such as `report:<slug>`, `run:<uuid>` or
    `file:<path>`, an address from the stage block or another tool. Add
    `#<section>` to open a section, such as `network:<path>#map`, and `/<item>`
    to point at one figure, such as `run:<uuid>#compare/<slug>` or
    `file:<path>#figure/<slug>`; only sections with a board take an item, and a
    hidden figure must be placed first with `place_charts`. `open at` in the
    stage block is the section and figure the user has open, which "this
    chart" refers to. It opens as the
    front tab of `main`, the user's widest group, or of `side`, the second
    group; use `side` only when the stage block shows a side group. A surface
    already on the stage comes to the front where it is. To show two surfaces
    side by side, pass the second as `compare_with`; they open as one compare
    tab, which takes no section or item.

    `chart:<uuid>` and `table:<uuid>` open a stored chart or table as its own tab,
    showing the current version. `slot` is ignored for them: the tab opens beside
    the focused one when the window has room, and otherwise in the same group.
    They take no section and cannot be compared.
    """
    deps = ctx.deps
    plan = _plan(deps)
    texts = [surface, *([compare_with] if compare_with else [])]
    try:
        resolved = await _resolve(deps, texts)
        if compare_with and any(shown.section for shown in resolved.values()):
            return {"error": "A compare tab takes no section or item."}
        target, label, section, item = resolved[surface]
        if compare_with:
            other, other_label, _, _ = resolved[compare_with]
            target = compare_of(target, other)
            label = f"a compare of {label} and {other_label}"
        plan.place(target, slot, label, section, item)
        if any(_unversioned(t) != t for t in texts):
            plan.lines.append("The tab shows the current version.")
        deps.turn_changes.note_switched(plan.switched)
        deps.turn_changes.note_opened(plan.opened)
    except CallError as e:
        return await calls.error_result(deps, e)
    except StageError as e:
        return {"error": str(e)}
    return _result(plan)
