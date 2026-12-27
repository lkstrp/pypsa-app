"""The stage tools against a real DB, through a turn context."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, cast

import pytest

from pypsa_app.backend.agent import effects
from pypsa_app.backend.agent.events import ref_parts
from pypsa_app.backend.agent.stage_tools import show_on_stage, toolset
from pypsa_app.backend.schemas.agent import (
    LayoutAdd,
    LayoutPane,
    LayoutPart,
    StageChild,
    StagePane,
    StageSplit,
    StageSurface,
    StageTab,
)
from pypsa_app.backend.services import boards
from tests.support.agent import deps_for, run_context
from tests.support.agent_monitors import add_run
from tests.support.compare_runs import run_with_members
from tests.support.documents import add_item, add_report
from tests.support.users import add_project, add_user, editor_access

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, User

RUN_A = "4f2a0000-0000-4000-8000-000000000001"
RUN_B = "9c1b0000-0000-4000-8000-000000000002"


def _pane(*tabs: tuple[str, str], active: int = 0) -> StagePane:
    return StagePane(
        type="pane",
        tabs=[StageTab(kind=k, id=i) for k, i in tabs],
        active=active,
    )


def _row(*groups: tuple[StagePane, int]) -> StageSplit:
    return StageSplit(
        type="split",
        dir="h",
        children=[StageChild(node=g, size=size) for g, size in groups],
    )


def _two_groups() -> StageSplit:
    return _row(
        (_pane(("map", "m1"), ("home", "home")), 60), (_pane(("run", RUN_A)), 40)
    )


def _ctx(db: Session, user: User, project: Project, **fields: object):
    fields.setdefault("stage", _two_groups())
    return run_context(deps_for(db, user=user, project_row=project, **fields))


def _parts(tool: str, result: dict) -> list[LayoutPart]:
    got = ref_parts(effects.of(toolset.tools[tool].tool_def), result)
    return [p.part for p in got]  # type: ignore[misc]


def _groups(part: LayoutPart) -> list[LayoutPane]:
    layout = part.layout
    if layout.type == "pane":
        return [layout]
    return [cast("LayoutPane", c.node) for c in layout.children]


def test_arrange_stage_is_gone_from_the_toolset() -> None:
    assert set(toolset.tools) == {"show_on_stage"}


async def test_main_goes_to_the_widest_group_as_the_active_tab(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    report = add_report(engine_db, proj, "Q3")

    result = await show_on_stage(
        _ctx(engine_db, user, proj), surface=f"report:{report.slug}"
    )

    (part,) = _parts("show_on_stage", result)
    shown = StageSurface(kind="report", id=str(report.id))
    assert part.adds == [
        LayoutAdd(
            surface=shown,
            slot="main",
            anchor=StageSurface(kind="map", id="m1"),
        )
    ]
    left, right = _groups(part)
    assert [t.kind for t in left.tabs] == ["map", "home", "report"]
    assert left.tabs[left.active] == shown
    assert [t.kind for t in right.tabs] == ["run"]
    requested = f"Requested report {report.slug} as a tab of group 1 (main)"
    assert result["lines"] == [f"{requested}, applies as the call ends."]


async def test_main_skips_a_pinned_group(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    pinned = StagePane(
        type="pane", tabs=[StageTab(kind="home", id="", pinned=True)], active=0
    )
    stage = _row((pinned, 70), (_pane(("run", RUN_A)), 30))

    result = await show_on_stage(
        _ctx(engine_db, user, proj, stage=stage), surface="map:europe"
    )

    (part,) = _parts("show_on_stage", result)
    assert [t.kind for t in _groups(part)[0].tabs] == ["home"]
    assert [t.kind for t in _groups(part)[1].tabs] == ["run", "map"]


async def test_main_goes_to_the_leftmost_of_equal_groups(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    stage = _row((_pane(("home", "home")), 50), (_pane(("run", RUN_A)), 50))

    result = await show_on_stage(
        _ctx(engine_db, user, proj, stage=stage), surface="map:europe"
    )

    (part,) = _parts("show_on_stage", result)
    assert [t.kind for t in _groups(part)[0].tabs] == ["home", "map"]


async def test_side_goes_to_the_second_group(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project

    result = await show_on_stage(
        _ctx(engine_db, user, proj), surface="map:europe", slot="side"
    )

    (part,) = _parts("show_on_stage", result)
    assert part.adds == [
        LayoutAdd(
            surface=StageSurface(kind="map", id="europe"),
            slot="side",
            anchor=StageSurface(kind="run", id=RUN_A),
        )
    ]
    left, right = _groups(part)
    assert len(left.tabs) == 2
    assert [t.id for t in right.tabs] == [RUN_A, "europe"]
    assert result["lines"] == [
        "Requested map europe as a tab of group 2 (side), applies as the call ends."
    ]


async def test_side_with_one_group_falls_back_to_main_and_says_so(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    stage = _pane(("home", "home"))

    result = await show_on_stage(
        _ctx(engine_db, user, proj, stage=stage), surface="map:europe", slot="side"
    )

    (part,) = _parts("show_on_stage", result)
    assert len(_groups(part)) == 1
    assert part.adds is not None
    assert part.adds[0].slot == "main"
    assert result["lines"] == [
        (
            "There is no side group. Requested map europe as a tab of group 1 "
            "(main), applies as the call ends."
        )
    ]


async def test_a_two_group_stage_stays_at_two_whatever_the_calls(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    ctx = _ctx(engine_db, user, proj)

    await show_on_stage(ctx, surface="map:a")
    await show_on_stage(ctx, surface="map:b", slot="side")
    result = await show_on_stage(ctx, surface="map:c", slot="side")

    (part,) = _parts("show_on_stage", result)
    assert len(_groups(part)) == 2
    assert part.adds is not None
    assert len(part.adds) == 3


async def test_an_empty_stage_creates_exactly_one_group(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    ctx = _ctx(engine_db, user, proj, stage=None)

    await show_on_stage(ctx, surface="map:a")
    result = await show_on_stage(ctx, surface="map:b", slot="side")

    (part,) = _parts("show_on_stage", result)
    assert part.layout.type == "pane"
    assert [t.id for t in part.layout.tabs] == ["a", "b"]
    assert part.adds is not None
    assert part.adds[0] == LayoutAdd(
        surface=StageSurface(kind="map", id="a"), slot="main", anchor=None
    )
    assert result["lines"][0] == (
        "Requested map a on the empty stage, applies as the call ends."
    )


async def test_a_surface_on_the_stage_activates_in_place(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    ctx = _ctx(engine_db, user, proj)

    result = await show_on_stage(ctx, surface="home:home", slot="side")

    (part,) = _parts("show_on_stage", result)
    left, right = _groups(part)
    assert [t.kind for t in left.tabs] == ["map", "home"]
    assert left.active == 1
    assert [t.kind for t in right.tabs] == ["run"]
    assert result["lines"] == [
        "Requested home home as the front tab of group 1, applies as the call ends."
    ]
    # Bringing a tab to the front opens nothing, so the turn's card counts nothing.
    assert ctx.deps.turn_changes.to_record().get("opened", []) == []


async def test_a_kind_without_an_id_is_addressed_by_its_kind(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    stage = _row((_pane(("home", "")), 50), (_pane(("map", "m")), 50))

    result = await show_on_stage(
        _ctx(engine_db, user, proj, stage=stage), surface="home:"
    )

    assert result["lines"] == [
        "Requested home as the front tab of group 1, applies as the call ends."
    ]


async def test_compare_with_places_one_compare_surface(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    report = add_report(engine_db, proj, "Q3")

    result = await show_on_stage(
        _ctx(engine_db, user, proj),
        surface=f"report:{report.slug}",
        compare_with="map:europe%20x",
    )

    (part,) = _parts("show_on_stage", result)
    assert part.adds is not None
    (add,) = part.adds
    assert add.surface == StageSurface(
        kind="compare", id=f"report:{report.id}|map:europe%2520x"
    )
    assert [t.kind for t in _groups(part)[0].tabs] == ["map", "home", "compare"]


async def test_a_compare_of_two_spellings_of_one_report_errors(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    report = add_report(engine_db, proj, "Q3")

    result = await show_on_stage(
        _ctx(engine_db, user, proj),
        surface=f"report:{report.slug}",
        compare_with=f"report:{report.id}",
    )

    assert result["error"] == "A compare needs two different surfaces."
    assert _parts("show_on_stage", result) == []


async def test_comparing_a_compare_errors(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project

    result = await show_on_stage(
        _ctx(engine_db, user, proj),
        surface="compare:map:a|map:b",
        compare_with="map:c",
    )

    assert "compare" in result["error"]
    assert _parts("show_on_stage", result) == []


async def test_an_unknown_slug_errors_and_emits_no_part(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project

    result = await show_on_stage(_ctx(engine_db, user, proj), surface="report:nope")

    assert "No report 'nope'" in result["error"]
    assert _parts("show_on_stage", result) == []


@pytest.mark.parametrize(
    "call",
    [
        pytest.param({"surface": f"run:{RUN_B}"}, id="surface"),
        pytest.param(
            {"surface": "map:a", "compare_with": f"run:{RUN_B}"}, id="compare-with"
        ),
    ],
)
async def test_a_run_outside_the_project_errors(
    engine_db: Session, owned_project: tuple[User, Project], call: dict[str, str]
) -> None:
    user, proj = owned_project
    other = add_project(engine_db, add_user(engine_db), name="other")
    add_run(engine_db, project=other, run_id=uuid.UUID(RUN_B))

    result = await show_on_stage(_ctx(engine_db, user, proj), **call)

    assert result["error"] == f"No run {RUN_B!r} in this project."
    assert _parts("show_on_stage", result) == []


async def test_what_the_tool_placed_lands_in_the_turn_record(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    report = add_report(engine_db, proj, "Q3")
    ctx = _ctx(engine_db, user, proj)

    await show_on_stage(ctx, surface=f"report:{report.slug}", slot="side")

    assert ctx.deps.turn_changes.to_record()["opened"] == [
        {"kind": "report", "id": str(report.id), "slot": "side"}
    ]
    assert ctx.deps.turn_changes.take_dirty()


async def test_an_address_yields_an_add_with_its_section(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    ctx = _ctx(engine_db, user, proj)

    result = await show_on_stage(ctx, surface="network:results/a.nc#map")

    (part,) = _parts("show_on_stage", result)
    assert part.adds[0].section == "map"
    assert part.adds[0].item is None
    assert result["lines"][0].startswith("Requested network a.nc at #map ")


@pytest.mark.parametrize("path", ["a.nc", "networks/c#d.record"])
@pytest.mark.parametrize("compared", [False, True])
async def test_a_bare_surface_adds_no_section(
    engine_db: Session,
    owned_project: tuple[User, Project],
    path: str,
    compared: bool,  # noqa: FBT001 - a parametrized case
) -> None:
    user, proj = owned_project

    result = await show_on_stage(
        _ctx(engine_db, user, proj),
        surface=f"network:{path}",
        compare_with="map:b" if compared else None,
    )

    (part,) = _parts("show_on_stage", result)
    assert (part.adds[0].section, part.adds[0].item) == (None, None)
    assert " at #" not in result["lines"][0]


async def test_a_section_only_switch_is_a_recorded_change(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    stage = _pane(("network", "a.nc"))
    ctx = _ctx(engine_db, user, proj, stage=stage)

    result = await show_on_stage(ctx, surface="network:a.nc#map")

    assert "error" not in result
    assert ctx.deps.turn_changes.switched == ["network:a.nc"]
    assert not ctx.deps.turn_changes.is_empty()
    assert ctx.deps.turn_changes.take_dirty()


@pytest.mark.parametrize(
    "call",
    [
        pytest.param({"surface": "network:a.nc#nope"}, id="unknown-section"),
        pytest.param({"surface": "home:home#x"}, id="kind-without-sections"),
        pytest.param({"surface": "network:a.nc#map/x"}, id="item-without-board"),
        pytest.param(
            {"surface": "compare:map:a|map:b#results"}, id="section-on-compare"
        ),
        pytest.param(
            {"surface": "network:a.nc#map", "compare_with": "map:b"},
            id="section-with-compare-with",
        ),
    ],
)
async def test_a_bad_address_errors_and_emits_no_part(
    engine_db: Session, owned_project: tuple[User, Project], call: dict[str, str]
) -> None:
    user, proj = owned_project

    result = await show_on_stage(_ctx(engine_db, user, proj), **call)

    assert "error" in result
    assert _parts("show_on_stage", result) == []


def _run_with_board(db: Session, user: User, project: Project) -> tuple[str, list[str]]:
    """A run with two members, and the slugs of its compare board's figures."""
    run = run_with_members(db, project)
    access = editor_access(project)
    figures = boards.board(db, access, "compare", str(run.id)).figures
    return str(run.id), [f.slug for f in figures if f.slug]


async def test_a_successful_section_and_item_address_yields_an_add_with_both(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    run_id, slugs = _run_with_board(engine_db, user, proj)
    board = boards.board(engine_db, editor_access(proj), "compare", run_id)
    entry_id = next(f.entry_id for f in board.figures if f.slug == slugs[0])

    result = await show_on_stage(
        _ctx(engine_db, user, proj), surface=f"run:{run_id}#compare/{slugs[0]}"
    )

    (part,) = _parts("show_on_stage", result)
    assert (part.adds[0].section, part.adds[0].item) == ("compare", entry_id)


def test_the_description_names_both_item_kinds() -> None:
    description = toolset.tools["show_on_stage"].tool_def.description
    assert "`chart:<uuid>`" in description
    assert "`table:<uuid>`" in description


@pytest.mark.parametrize("kind", ["chart", "table"])
@pytest.mark.parametrize("slot", ["main", "side"])
async def test_an_item_leaves_its_place_to_the_browser(
    engine_db: Session,
    owned_project: tuple[User, Project],
    kind: str,
    slot: str,
) -> None:
    user, proj = owned_project
    item = add_item(engine_db, proj, kind, "Capex")
    ctx = _ctx(engine_db, user, proj)

    result = await show_on_stage(ctx, surface=f"{kind}:{item.id}@1", slot=slot)

    (part,) = _parts("show_on_stage", result)
    shown = StageSurface(kind=kind, id=str(item.id))
    assert part.adds == [LayoutAdd(surface=shown, slot="side", anchor=None)]
    _, right = _groups(part)
    assert right.tabs[-1] == shown
    assert right.active == 0
    assert result["lines"] == [
        (
            f"Requested {kind} Capex, applies as the call ends. It opens beside the "
            "focused tab when the window has room, and otherwise as a tab in the "
            "same group."
        ),
        "The tab shows the current version.",
    ]


async def test_an_item_on_an_empty_stage_and_again_stays_one_tab(
    engine_db: Session, owned_project: tuple[User, Project]
) -> None:
    user, proj = owned_project
    item = add_item(engine_db, proj, "chart")
    ctx = _ctx(engine_db, user, proj, stage=None, view_line="empty")

    await show_on_stage(ctx, surface=f"chart:{item.id}")
    result = await show_on_stage(ctx, surface=f"chart:{item.id}")

    (part,) = _parts("show_on_stage", result)
    assert [len(g.tabs) for g in _groups(part)] == [1]
    assert [(a.slot, a.anchor) for a in part.adds] == [("side", None)] * 2


@pytest.mark.parametrize(
    ("surface", "compare_with", "words"),
    [
        ("chart:{id}#results", None, "no sections"),
        ("chart:{id}", "home:home", "one figure"),
        ("home:home", "chart:{id}@1", "one figure"),
    ],
)
async def test_an_item_takes_no_section_or_compare(
    engine_db: Session,
    owned_project: tuple[User, Project],
    surface: str,
    compare_with: str | None,
    words: str,
) -> None:
    user, proj = owned_project
    item = add_item(engine_db, proj, "chart")

    result = await show_on_stage(
        _ctx(engine_db, user, proj),
        surface=surface.format(id=item.id),
        compare_with=compare_with and compare_with.format(id=item.id),
    )

    assert words in result["error"]
    assert _parts("show_on_stage", result) == []
