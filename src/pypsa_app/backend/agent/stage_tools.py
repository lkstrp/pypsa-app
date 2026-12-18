"""The stage family: opening and arranging the user's panes and tabs."""

from typing import Any, Literal

from pydantic_ai import RunContext
from pydantic_ai.toolsets import FunctionToolset

from pypsa_app.backend.agent import calls, effects, family
from pypsa_app.backend.agent.calls import CallError
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.schemas.agent import LayoutPart, StageSurface
from pypsa_app.backend.services.assistant.stage import (
    PaneSpec,
    SplitSpec,
    StageError,
    StagePlan,
    resolve_surface,
    spec_surfaces,
)

toolset: FunctionToolset[TurnDeps] = FunctionToolset(id="stage")

# Both tools edit one plan and return a snapshot of it, and the turn keeps the
# last snapshot delivered as its layout. Running them as barriers delivers the
# snapshots in call order, so an older one never lands last.


def available(deps: TurnDeps) -> bool:
    """Show the stage tools when the message carried a view context.

    An empty stage counts as sent; no view context hides them.
    """
    return deps.view_line is not None


instructions = family.instructions(toolset, available)


def _plan(deps: TurnDeps) -> StagePlan:
    if deps.stage_plan is None:
        deps.stage_plan = StagePlan(deps.stage, deps.focused_pane)
    return deps.stage_plan


def _result(plan: StagePlan) -> dict[str, Any]:
    """Return the plan so far, which `ref_parts` turns into the one layout part."""
    part: LayoutPart = plan.part()
    return part.model_dump(mode="json", exclude={"type"})


async def _resolve(
    deps: TurnDeps, texts: list[str]
) -> dict[str, tuple[StageSurface, str]]:
    return await calls.call(
        deps,
        lambda db, access: {t: resolve_surface(db, access, t) for t in texts},
        action="resolve_surface",
        write=False,
    )


@effects.tool(toolset, touches=frozenset(), part=LayoutPart, sequential=True)
async def show_on_stage(
    ctx: RunContext[TurnDeps],
    surface: str,
    place: Literal["beside", "below", "tab"] = "beside",
    of: int | str | None = None,
) -> dict[str, Any]:
    """Show a report, run, network or other surface on the user's stage.

    `surface` is `kind:id`, such as `report:<slug>` or `run:<uuid>`, an address
    from the stage block or another tool. `place` opens it `beside` (to the
    right of) or `below` the pane `of`, or as a `tab` in that pane; a `tab` for
    a surface already on the stage brings it to the front where it is. `of` is
    a pane position or a `kind:id` on the stage, and defaults to the pane the
    user used last. Opening panes beside or below is fine at any time; the
    user's pinned and unsaved surfaces stay where they are.
    """
    deps = ctx.deps
    plan = _plan(deps)
    texts = [surface, *([of] if isinstance(of, str) else [])]
    try:
        resolved = await _resolve(deps, texts)
        anchor = plan.position_of(resolved[of][0]) if isinstance(of, str) else of
        target, label = resolved[surface]
        if place == "tab":
            plan.show_in(target, anchor, label)
        else:
            plan.add(target, "right" if place == "beside" else "bottom", anchor, label)
    except CallError as e:
        return await calls.error_result(deps, e)
    except StageError as e:
        return {"error": str(e)}
    return _result(plan)


@effects.tool(toolset, touches=frozenset(), part=LayoutPart, sequential=True)
async def arrange_stage(
    ctx: RunContext[TurnDeps], layout: PaneSpec | SplitSpec
) -> dict[str, Any]:
    """Rearrange the user's stage into a layout of up to 4 panes.

    A pane is `{"pane": n}` to keep pane n as it is, `{"pane": n, "show": s}`
    to put surface `s` in front there, or `{"tabs": [...], "show": s}` for a
    new pane. A split is `{"split": "h"|"v", "children": [...], "sizes": [...]}`
    with 2 to 4 children; `h` puts children side by side, `v` stacked, and
    `sizes` are percentages adding up to 100. Surfaces are `kind:id` strings.
    Positions are those of the latest layout shown. Reach for this to
    reorganise; to just open something, use `show_on_stage`.
    """
    deps = ctx.deps
    plan = _plan(deps)
    try:
        resolved = await _resolve(deps, spec_surfaces(layout))
        plan.arrange(layout, {t: s for t, (s, _) in resolved.items()})
    except CallError as e:
        return await calls.error_result(deps, e)
    except StageError as e:
        return {"error": str(e)}
    return _result(plan)
