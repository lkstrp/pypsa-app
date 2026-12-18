"""The stage tools against a real DB, through a turn context."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.agent import effects
from pypsa_app.backend.agent.events import ref_parts
from pypsa_app.backend.agent.stage_tools import arrange_stage, show_on_stage, toolset
from pypsa_app.backend.schemas.agent import (
    LayoutAdd,
    LayoutPart,
    StagePane,
    StageSplit,
    StageSurface,
    StageTab,
)
from pypsa_app.backend.services.assistant.stage import PaneSpec, SplitSpec
from pypsa_app.backend.services.reports import document
from tests.support.agent import deps_for, run_context
from tests.support.agent_monitors import add_run
from tests.support.settings import settings_override
from tests.support.users import add_project, add_user, editor_access

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, User

RUN_A = "4f2a0000-0000-4000-8000-000000000001"
RUN_B = "9c1b0000-0000-4000-8000-000000000002"


@pytest.fixture
def project(engine_db: Session, tmp_path: Path) -> tuple[User, Project]:
    settings_override(mode="server", app={"data_dir": str(tmp_path)})
    user = add_user(engine_db)
    return user, add_project(engine_db, user)


def _pane(*tabs: tuple[str, str], active: int = 0) -> StagePane:
    return StagePane(
        type="pane",
        tabs=[StageTab(kind=k, id=i) for k, i in tabs],
        active=active,
    )


def _two_panes() -> StageSplit:
    return StageSplit.model_validate(
        {
            "type": "split",
            "dir": "h",
            "children": [
                {"node": _pane(("library", "library"), ("home", "home")), "size": 50},
                {"node": _pane(("run", RUN_A)), "size": 50},
            ],
        }
    )


def _ctx(db: Session, user: User, project: Project, **fields: object):
    fields.setdefault("stage", _two_panes())
    fields.setdefault("focused_pane", 1)
    return run_context(deps_for(db, user=user, project_row=project, **fields))


def _parts(tool: str, result: dict) -> list[LayoutPart]:
    got = ref_parts(effects.of(toolset.tools[tool].tool_def), result)
    return [p.part for p in got]  # type: ignore[misc]


async def test_beside_emits_a_layout_part_with_an_add_anchor_and_line(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project
    report = document.create_report(engine_db, editor_access(proj, user), "Q3", "")

    result = await show_on_stage(
        _ctx(engine_db, user, proj), surface=f"report:{report.slug}"
    )

    (part,) = _parts("show_on_stage", result)
    assert isinstance(part, LayoutPart)
    assert part.adds == [
        LayoutAdd(
            surface=StageSurface(kind="report", id=str(report.id)),
            edge="right",
            anchor=StageSurface(kind="library", id="library"),
        )
    ]
    assert part.lines == [
        "Requested report Q3 beside pane 1 (left), applies when the reply ends."
    ]
    assert part.layout.type == "split"
    assert len(part.layout.children) == 3


async def test_a_second_call_in_the_turn_carries_both_changes(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project
    ctx = _ctx(engine_db, user, proj)

    await show_on_stage(ctx, surface="map:europe")
    result = await show_on_stage(ctx, surface="map:asia", place="below", of=3)

    (part,) = _parts("show_on_stage", result)
    assert [(a.surface.id, a.edge) for a in part.adds or []] == [
        ("europe", "right"),
        ("asia", "bottom"),
    ]
    assert len(part.lines) == 2
    assert part.lines[1].startswith("Requested map asia below pane ")
    assert part.lines[1].endswith(", applies when the reply ends.")
    assert len(part.layout.children) == 3
    nested = part.layout.children[2].node
    assert nested.type == "split"
    assert nested.dir == "v"


@pytest.mark.parametrize("place", ["beside", "below", "tab"])
async def test_an_empty_stage_opens_the_surface_as_its_only_pane(
    engine_db: Session, project: tuple[User, Project], place: str
) -> None:
    user, proj = project
    ctx = _ctx(engine_db, user, proj, stage=None, focused_pane=None)

    result = await show_on_stage(ctx, surface="map:europe", place=place)

    (part,) = _parts("show_on_stage", result)
    europe = StageSurface(kind="map", id="europe")
    assert part.layout.model_dump() == {
        "type": "pane",
        "tabs": [europe.model_dump()],
        "active": 0,
        "continues": None,
    }
    assert [(a.surface, a.anchor) for a in part.adds or []] == [(europe, None)]
    assert part.lines == [
        "Requested map europe on the empty stage, applies when the reply ends."
    ]


async def test_an_empty_stage_has_no_pane_to_address(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project
    ctx = _ctx(engine_db, user, proj, stage=None, focused_pane=None)

    result = await show_on_stage(ctx, surface="map:europe", of=1)

    assert "empty" in result["error"]


async def test_a_tab_call_after_a_beside_drops_the_adds(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project
    ctx = _ctx(engine_db, user, proj)

    await show_on_stage(ctx, surface="map:europe")
    result = await show_on_stage(ctx, surface="map:asia", place="tab", of=2)

    (part,) = _parts("show_on_stage", result)
    assert part.adds is None
    assert len(part.lines) == 2
    pane = part.layout.children[1].node
    assert pane.type == "pane"
    assert ([t.id for t in pane.tabs], pane.active) == (["europe", "asia"], 1)


async def test_a_tab_for_a_surface_on_the_stage_focuses_it_where_it_is(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project

    result = await show_on_stage(
        _ctx(engine_db, user, proj), surface="home:home", place="tab", of=2
    )

    (part,) = _parts("show_on_stage", result)
    first = part.layout.children[0].node
    assert first.type == "pane"
    assert (first.active, len(first.tabs)) == (1, 2)
    assert part.lines == [
        "Requested home home as the front tab of pane 1, applies when the reply ends."
    ]


async def test_a_kind_without_an_id_is_addressed_by_its_kind(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project
    stage = StageSplit.model_validate(
        {
            "type": "split",
            "dir": "h",
            "children": [
                {"node": _pane(("library", "")), "size": 50},
                {"node": _pane(("home", "")), "size": 50},
            ],
        }
    )
    ctx = _ctx(engine_db, user, proj, stage=stage)

    result = await show_on_stage(ctx, surface="library:", place="tab", of="home:")

    (part,) = _parts("show_on_stage", result)
    assert part.lines == [
        "Requested library as the front tab of pane 1, applies when the reply ends."
    ]


async def test_arrange_keeps_a_pane_by_position_and_names_what_it_continues(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project

    result = await arrange_stage(
        _ctx(engine_db, user, proj),
        layout=SplitSpec(
            split="v",
            children=[PaneSpec(pane=2), PaneSpec(tabs=["map:europe"])],
            sizes=[70, 30],
        ),
    )

    (part,) = _parts("arrange_stage", result)
    assert part.adds is None
    assert part.lines == ["Requested a stage of 2 panes, applies when the reply ends."]
    assert part.layout.type == "split"
    assert part.layout.dir == "v"
    kept, fresh = part.layout.children
    assert (kept.size, fresh.size) == (70, 30)
    assert kept.node.type == "pane"
    assert kept.node.tabs == [StageSurface(kind="run", id=RUN_A)]
    assert kept.node.continues == StageSurface(kind="run", id=RUN_A)
    assert fresh.node.continues is None


async def test_a_kept_pane_with_new_tabs_shows_the_first(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project
    stage = _pane(("map", "a"), ("map", "b"), ("map", "c"), active=2)
    ctx = _ctx(engine_db, user, proj, stage=stage)

    result = await arrange_stage(
        ctx, layout=PaneSpec(pane=1, tabs=["map:x", "map:y", "map:z"])
    )

    (part,) = _parts("arrange_stage", result)
    assert part.layout.type == "pane"
    assert part.layout.active == 0


async def test_an_unknown_slug_errors_and_emits_no_part(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project

    result = await show_on_stage(_ctx(engine_db, user, proj), surface="report:nope")

    assert "No report 'nope'" in result["error"]
    assert _parts("show_on_stage", result) == []


async def test_a_run_outside_the_project_errors(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project
    other = add_project(engine_db, add_user(engine_db), name="other")
    add_run(engine_db, project=other, run_id=uuid.UUID(RUN_B))

    result = await show_on_stage(_ctx(engine_db, user, proj), surface=f"run:{RUN_B}")

    assert result["error"] == f"No run {RUN_B!r} in this project."
    assert _parts("show_on_stage", result) == []


async def test_an_unknown_pane_errors_and_emits_no_part(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project

    result = await show_on_stage(
        _ctx(engine_db, user, proj), surface="map:europe", of=5
    )

    assert result["error"] == "There is no pane 5; the stage has 2."
    assert _parts("show_on_stage", result) == []


async def test_a_fifth_pane_errors_and_emits_no_part(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project
    ctx = _ctx(engine_db, user, proj)
    await show_on_stage(ctx, surface="map:a")
    await show_on_stage(ctx, surface="map:b")

    result = await show_on_stage(ctx, surface="map:c", place="below")

    assert "4 panes" in result["error"]
    assert _parts("show_on_stage", result) == []


async def test_arranging_more_than_four_panes_errors_and_keeps_the_plan(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project
    ctx = _ctx(engine_db, user, proj)
    row = SplitSpec(
        split="h",
        children=[PaneSpec(tabs=["map:a"]), PaneSpec(tabs=["map:b"])],
    )

    result = await arrange_stage(
        ctx,
        layout=SplitSpec(split="v", children=[row, row, PaneSpec(tabs=["map:c"])]),
    )

    assert "at most 4 panes" in result["error"]
    assert _parts("arrange_stage", result) == []
    assert ctx.deps.stage_plan is not None
    assert ctx.deps.stage_plan.lines == []


async def test_arranging_an_unknown_pane_errors(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project

    result = await arrange_stage(
        _ctx(engine_db, user, proj),
        layout=SplitSpec(split="h", children=[PaneSpec(pane=1), PaneSpec(pane=3)]),
    )

    assert result["error"] == "There is no pane 3; the stage has 2."
