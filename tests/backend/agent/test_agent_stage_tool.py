"""The stage tools against a real DB, through a turn context."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.agent import effects
from pypsa_app.backend.agent.events import ref_parts
from pypsa_app.backend.agent.stage_tools import show_on_stage, toolset
from pypsa_app.backend.schemas.agent import (
    LayoutAdd,
    LayoutPane,
    LayoutPart,
    MessageContext,
    StageChild,
    StagePane,
    StageSplit,
    StageSurface,
    StageTab,
    groups_of,
)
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
    return groups_of(part.layout)


def test_arrange_stage_is_gone_from_the_toolset() -> None:
    assert set(toolset.tools) == {"show_on_stage"}


async def test_main_goes_to_the_widest_group_as_the_active_tab(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project
    report = document.create_report(engine_db, editor_access(proj, user), "Q3", "")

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
    assert part.lines == [
        "Requested report Q3 as a tab of group 1 (main), applies when the reply ends."
    ]


async def test_main_skips_a_pinned_group(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project
    pinned = StagePane(
        type="pane", tabs=[StageTab(kind="library", id="", pinned=True)], active=0
    )
    stage = _row((pinned, 70), (_pane(("run", RUN_A)), 30))

    result = await show_on_stage(
        _ctx(engine_db, user, proj, stage=stage), surface="map:europe"
    )

    (part,) = _parts("show_on_stage", result)
    assert [t.kind for t in _groups(part)[0].tabs] == ["library"]
    assert [t.kind for t in _groups(part)[1].tabs] == ["run", "map"]


async def test_main_goes_to_the_leftmost_of_equal_groups(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project
    stage = _row((_pane(("home", "home")), 50), (_pane(("run", RUN_A)), 50))

    result = await show_on_stage(
        _ctx(engine_db, user, proj, stage=stage), surface="map:europe"
    )

    (part,) = _parts("show_on_stage", result)
    assert [t.kind for t in _groups(part)[0].tabs] == ["home", "map"]


async def test_side_goes_to_the_second_group(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project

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
    assert part.lines == [
        "Requested map europe as a tab of group 2 (side), applies when the reply ends."
    ]


async def test_side_with_one_group_falls_back_to_main_and_says_so(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project
    stage = _pane(("home", "home"))

    result = await show_on_stage(
        _ctx(engine_db, user, proj, stage=stage), surface="map:europe", slot="side"
    )

    (part,) = _parts("show_on_stage", result)
    assert len(_groups(part)) == 1
    assert part.adds is not None
    assert part.adds[0].slot == "main"
    assert part.lines == [
        (
            "There is no side group. Requested map europe as a tab of group 1 "
            "(main), applies when the reply ends."
        )
    ]


async def test_a_two_group_stage_stays_at_two_whatever_the_calls(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project
    ctx = _ctx(engine_db, user, proj)

    await show_on_stage(ctx, surface="map:a")
    await show_on_stage(ctx, surface="map:b", slot="side")
    result = await show_on_stage(ctx, surface="map:c", slot="side")

    (part,) = _parts("show_on_stage", result)
    assert len(_groups(part)) == 2
    assert part.adds is not None
    assert len(part.adds) == 3


async def test_an_empty_stage_creates_exactly_one_group(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project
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
    assert part.lines[0] == (
        "Requested map a on the empty stage, applies when the reply ends."
    )


async def test_a_surface_on_the_stage_activates_in_place(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project

    result = await show_on_stage(
        _ctx(engine_db, user, proj), surface="home:home", slot="side"
    )

    (part,) = _parts("show_on_stage", result)
    left, right = _groups(part)
    assert [t.kind for t in left.tabs] == ["map", "home"]
    assert left.active == 1
    assert [t.kind for t in right.tabs] == ["run"]
    assert part.lines == [
        "Requested home home as the front tab of group 1, applies when the reply ends."
    ]


async def test_a_kind_without_an_id_is_addressed_by_its_kind(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project
    stage = _row((_pane(("library", "")), 50), (_pane(("home", "")), 50))

    result = await show_on_stage(
        _ctx(engine_db, user, proj, stage=stage), surface="library:"
    )

    (part,) = _parts("show_on_stage", result)
    assert part.lines == [
        "Requested library as the front tab of group 1, applies when the reply ends."
    ]


async def test_compare_with_places_one_compare_surface(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project
    report = document.create_report(engine_db, editor_access(proj, user), "Q3", "")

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


async def test_a_compare_of_a_foreign_run_errors(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project
    other = add_project(engine_db, add_user(engine_db), name="other")
    add_run(engine_db, project=other, run_id=uuid.UUID(RUN_B))

    result = await show_on_stage(
        _ctx(engine_db, user, proj), surface="map:a", compare_with=f"run:{RUN_B}"
    )

    assert result["error"] == f"No run {RUN_B!r} in this project."
    assert _parts("show_on_stage", result) == []


async def test_a_compare_of_two_spellings_of_one_report_errors(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project
    report = document.create_report(engine_db, editor_access(proj, user), "Q3", "")

    result = await show_on_stage(
        _ctx(engine_db, user, proj),
        surface=f"report:{report.slug}",
        compare_with=f"report:{report.id}",
    )

    assert result["error"] == "A compare needs two different surfaces."
    assert _parts("show_on_stage", result) == []


async def test_comparing_a_compare_errors(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project

    result = await show_on_stage(
        _ctx(engine_db, user, proj),
        surface="compare:map:a|map:b",
        compare_with="map:c",
    )

    assert "compare" in result["error"]
    assert _parts("show_on_stage", result) == []


async def test_a_four_pane_legacy_context_flattens_to_three_groups(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project
    legacy = MessageContext.model_validate(
        {
            "stage": {
                "type": "split",
                "dir": "h",
                "children": [
                    {"node": _pane((k, i)).model_dump(), "size": 25}
                    for k, i in (
                        ("home", "h"),
                        ("map", "a"),
                        ("map", "b"),
                        ("map", "c"),
                    )
                ],
            }
        }
    )

    result = await show_on_stage(
        _ctx(engine_db, user, proj, stage=legacy.stage), surface="map:new"
    )

    (part,) = _parts("show_on_stage", result)
    groups = _groups(part)
    assert len(groups) == 3
    assert [t.id for t in groups[2].tabs] == ["b", "c", "new"]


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


def test_a_stored_edge_add_opens_in_main() -> None:
    add = LayoutAdd.model_validate(
        {"surface": {"kind": "map", "id": "a"}, "edge": "right", "anchor": None}
    )
    assert add.slot == "main"
