"""The stage as turn context: group flattening, roles and the rendered block."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import Report
from pypsa_app.backend.schemas.agent import MessageContext, StageSurface, groups_of
from pypsa_app.backend.services.assistant.stage import (
    STAGE_SURFACE_KINDS,
    StageError,
    compare_of,
    describe_stage,
    resolve_surface,
    roles,
)
from pypsa_app.backend.services.reports import document
from tests.support.users import add_project, add_user, editor_access

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def _pane(*tabs: dict, active: int = 0) -> dict:
    return {"type": "pane", "tabs": list(tabs), "active": active}


def _tab(kind: str, id_: str, **flags: bool) -> dict:
    return {"kind": kind, "id": id_, **flags}


def _split(dir_: str, *children: tuple[dict, int]) -> dict:
    return {
        "type": "split",
        "dir": dir_,
        "children": [{"node": n, "size": s} for n, s in children],
    }


def _context(stage: dict | None, **extra) -> MessageContext:
    return MessageContext.model_validate({"stage": stage, **extra})


def _report(db: Session, project, name: str, slug: str) -> Report:
    report = Report(project_id=project.id, name=name, slug=slug, markdown="")
    db.add(report)
    db.commit()
    return report


def test_a_tree_flattens_to_one_group_per_top_level_child() -> None:
    stage = _context(
        _split(
            "h",
            (_pane(_tab("map", "m")), 50),
            (
                _split(
                    "v",
                    (_pane(_tab("home", "h")), 60),
                    (_pane(_tab("library", "l")), 40),
                ),
                50,
            ),
        )
    ).stage

    groups = groups_of(stage)

    assert [[t.kind for t in g.tabs] for g in groups] == [["map"], ["home", "library"]]
    assert [c.size for c in stage.children] == [50, 50]


def test_a_vertical_split_is_one_group() -> None:
    stage = _context(
        _split(
            "v", (_pane(_tab("map", "m")), 50), (_pane(_tab("home", "h"), active=0), 50)
        )
    ).stage

    assert [t.kind for t in stage.tabs] == ["map", "home"]


def test_four_panes_fold_into_the_third_group_and_sizes_stay_whole() -> None:
    stage = _context(
        _split("h", *[(_pane(_tab("map", str(i))), 25) for i in range(4)])
    ).stage

    assert [[t.id for t in g.tabs] for g in groups_of(stage)] == [
        ["0"],
        ["1"],
        ["2", "3"],
    ]
    assert [c.size for c in stage.children] == [25, 25, 50]


def test_a_repeated_surface_stays_in_its_first_group() -> None:
    stage = _context(
        _split(
            "h",
            (_pane(_tab("map", "a")), 50),
            (_pane(_tab("map", "a"), _tab("map", "b"), active=0), 50),
        )
    ).stage

    assert [[t.id for t in g.tabs] for g in groups_of(stage)] == [["a"], ["b"]]


def test_a_focused_pane_maps_to_its_group() -> None:
    context = _context(
        _split("h", *[(_pane(_tab("map", str(i))), 25) for i in range(4)]), focused=4
    )

    assert context.focused == 3


def test_the_block_lists_every_group_and_every_kind(db: Session) -> None:
    project = add_project(db, add_user(db))
    report = _report(db, project, "Costs", "costs")
    context = _context(
        _split(
            "h",
            (
                _pane(
                    _tab("report", str(report.id), pinned=True),
                    _tab("network", "results/base.nc"),
                    active=1,
                ),
                30,
            ),
            (
                _pane(
                    _tab("map", "main"),
                    _tab("library", "all"),
                    _tab("activity", "feed", by_assistant=True),
                    _tab("home", "start"),
                    _tab("brand-new", "z9"),
                ),
                70,
            ),
        ),
        focused=2,
    )

    view = describe_stage(db, project.id, context)

    expected = [
        "The user's stage has 2 groups. The last-used group is group 2.",
        "group 1 (left, side):",
        '- report "Costs", address report:costs (pinned)',
        '- network "base.nc", address network:results/base.nc (shown)',
        "group 2 (right, main, last used):",
        '- map "main", address map:main (shown)',
        '- library "Project overview", address library:all',
        '- activity "Runs", address activity:feed (placed by the assistant)',
        '- home "start", address home:start',
        '- brand-new "z9", address brand-new:z9',
    ]
    assert view.line == "\n".join(expected)
    assert view.stage == context.stage


def test_a_kind_without_an_id_is_named_by_its_kind(db: Session) -> None:
    project = add_project(db, add_user(db))
    context = _context(_pane(_tab("library", "")), focused=1)

    view = describe_stage(db, project.id, context)

    assert '- library "Project overview", address library: (shown)' in view.line


def test_a_report_of_another_project_is_left_out(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    foreign = _report(db, add_project(db, user), "Elsewhere", "elsewhere")
    context = _context(
        _pane(_tab("report", str(foreign.id)), _tab("map", "main")), focused=1
    )

    view = describe_stage(db, project.id, context)

    assert "Elsewhere" not in (view.line or "")
    assert "elsewhere" not in (view.line or "")
    assert "map" in (view.line or "")
    assert view.focused_report_id is None


def test_the_focused_report_follows_the_focused_groups_shown_tab(db: Session) -> None:
    project = add_project(db, add_user(db))
    a = _report(db, project, "A", "a")
    b = _report(db, project, "B", "b")
    stage = _split(
        "h",
        (_pane(_tab("report", str(a.id))), 50),
        (_pane(_tab("report", str(a.id)), _tab("report", str(b.id)), active=1), 50),
    )

    assert (
        describe_stage(db, project.id, _context(stage, focused=1)).focused_report_id
        == a.id
    )
    second = describe_stage(db, project.id, _context(stage, focused=2))
    assert second.focused_report_id == b.id
    assert describe_stage(db, project.id, _context(stage)).focused_report_id is None


def test_a_context_without_a_stage_says_the_stage_is_empty(db: Session) -> None:
    project = add_project(db, add_user(db))
    view = describe_stage(db, project.id, _context(None))

    assert view.line == "The user's stage is empty."
    assert view.stage is None


def test_a_focused_tab_ref_is_rejected() -> None:
    with pytest.raises(ValidationError):
        _context(None, focused={"kind": "map", "id": "m"})


def test_fifty_one_tabs_are_rejected() -> None:
    stage = _split(
        "h",
        (_pane(*[_tab("map", str(i)) for i in range(26)]), 50),
        (_pane(*[_tab("map", f"b{i}") for i in range(25)]), 50),
    )

    with pytest.raises(ValidationError, match="tabs"):
        _context(stage)


def test_a_report_tab_needs_a_uuid() -> None:
    with pytest.raises(ValidationError):
        _context(_pane(_tab("report", "not-a-uuid")))


def test_the_client_fixture_covers_exactly_the_server_surface_kinds() -> None:
    fixture = Path(__file__).parents[3] / "fixtures" / "stage_surface_kinds.json"

    assert set(json.loads(fixture.read_text())) == STAGE_SURFACE_KINDS


def test_an_unknown_surface_kind_is_refused_with_the_valid_kinds(db: Session) -> None:
    access = editor_access(add_project(db, add_user(db)))

    with pytest.raises(UnprocessableError, match="chart") as e:
        resolve_surface(db, access, "chart:x")

    assert all(kind in str(e.value) for kind in STAGE_SURFACE_KINDS)


def test_a_compare_tab_is_named_after_its_halves(db: Session) -> None:
    project = add_project(db, add_user(db))
    a = _report(db, project, "A", "a")
    compare = f"report:{a.id}|network:results%2Fbase.nc"

    view = describe_stage(
        db, project.id, _context(_pane(_tab("compare", compare)), focused=1)
    )

    assert (
        f'- compare "Compare \u00b7 A, base.nc", address compare:{compare} (shown)'
        in view.line
    )


def test_a_compare_resolves_each_half_and_refuses_a_nested_compare(db: Session) -> None:
    access = editor_access(add_project(db, add_user(db)))

    surface, _ = resolve_surface(db, access, "compare:map:a|home:h%20x")

    assert surface.id == "map:a|home:h%20x"
    with pytest.raises(UnprocessableError, match="compare"):
        resolve_surface(db, access, "compare:map:a|compare:map:b|map:c")
    with pytest.raises(UnprocessableError, match="No run"):
        resolve_surface(db, access, f"compare:map:a|run:{uuid.uuid4()}")


def test_a_compare_of_a_surface_with_itself_is_refused(db: Session) -> None:
    access = editor_access(add_project(db, add_user(db)))
    report = document.create_report(db, access, "Q3", "")

    with pytest.raises(UnprocessableError, match="two different"):
        resolve_surface(db, access, f"compare:report:{report.id}|report:{report.id}")
    with pytest.raises(StageError, match="two different"):
        compare_of(StageSurface(kind="map", id="a"), StageSurface(kind="map", id="a"))


def test_main_is_the_widest_unpinned_group_and_side_the_next() -> None:
    stage = _context(
        _split(
            "h",
            (_pane(_tab("library", "", pinned=True)), 40),
            (_pane(_tab("map", "a")), 30),
            (_pane(_tab("map", "b")), 30),
        )
    ).stage
    groups = [
        (g, c.size) for g, c in zip(groups_of(stage), stage.children, strict=True)
    ]

    main, side = roles(groups, {("library", "")})

    assert main is groups[1][0]
    assert side is groups[2][0]
