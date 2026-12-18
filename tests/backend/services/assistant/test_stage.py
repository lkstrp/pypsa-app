"""The stage tree as turn context: pane order, placement and the rendered block."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import Report
from pypsa_app.backend.schemas.agent import MessageContext
from pypsa_app.backend.services.assistant.stage import (
    STAGE_SURFACE_KINDS,
    describe_stage,
    pane_positions,
    placement,
    resolve_surface,
)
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


def test_panes_read_depth_first_and_get_a_phrase_each() -> None:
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

    panes = pane_positions(stage)

    assert [p.tabs[0].kind for p in panes] == ["map", "home", "library"]
    assert placement(stage) == ["left", "top right", "bottom right"]


def test_a_lone_pane_is_the_whole_stage() -> None:
    stage = _context(_pane(_tab("home", "x"))).stage

    assert placement(stage) == ["whole stage"]


def test_the_block_lists_every_pane_and_every_kind(db: Session) -> None:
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
                _split(
                    "v",
                    (_pane(_tab("map", "main"), _tab("library", "all")), 50),
                    (
                        _pane(
                            _tab("activity", "feed", by_assistant=True),
                            _tab("home", "start"),
                            _tab("brand-new", "z9"),
                        ),
                        50,
                    ),
                ),
                70,
            ),
        ),
        focused=3,
    )

    view = describe_stage(db, project.id, context)

    expected = [
        "The user's stage has 3 panes. The last-used pane is pane 3.",
        "pane 1 (left, 30%):",
        '- report "Costs", address report:costs (pinned)',
        '- network "base.nc", address network:results/base.nc (shown)',
        "pane 2 (top right, 50%):",
        '- map "main", address map:main (shown)',
        '- library "all", address library:all',
        "pane 3 (bottom right, 50%), last used:",
        '- activity "feed", address activity:feed (shown, placed by the assistant)',
        '- home "start", address home:start',
        '- brand-new "z9", address brand-new:z9',
    ]
    assert view.line == "\n".join(expected)
    assert view.stage == context.stage


def test_a_kind_without_an_id_is_named_by_its_kind(db: Session) -> None:
    project = add_project(db, add_user(db))
    context = _context(_pane(_tab("library", "")), focused=1)

    view = describe_stage(db, project.id, context)

    assert '- library "library", address library: (shown)' in view.line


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


def test_the_focused_report_follows_the_focused_panes_shown_tab(db: Session) -> None:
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
    assert second.focused_pane == 2
    assert describe_stage(db, project.id, _context(stage)).focused_report_id is None


def test_a_context_without_a_stage_says_the_stage_is_empty(db: Session) -> None:
    project = add_project(db, add_user(db))
    view = describe_stage(db, project.id, _context(None))

    assert view.line == "The user's stage is empty."
    assert view.stage is None


def test_a_focused_tab_ref_is_rejected() -> None:
    with pytest.raises(ValidationError):
        _context(None, focused={"kind": "map", "id": "m"})


def test_five_panes_are_rejected() -> None:
    five = _split(
        "h",
        *[(_pane(_tab("map", str(i))), 20) for i in range(4)],
    )
    five["children"][3]["node"] = _split(
        "v", (_pane(_tab("map", "a")), 50), (_pane(_tab("map", "b")), 50)
    )

    with pytest.raises(ValidationError, match="panes"):
        _context(five)


def test_fifty_one_tabs_are_rejected() -> None:
    stage = _split(
        "h",
        (_pane(*[_tab("map", str(i)) for i in range(26)]), 50),
        (_pane(*[_tab("map", str(i)) for i in range(25)]), 50),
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
