"""The stage as turn context: group flattening, roles and the rendered block."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.schemas.agent import MessageContext, StageSurface, flat_groups
from pypsa_app.backend.services import boards
from pypsa_app.backend.services.assistant.stage import (
    STAGE_SURFACE_KINDS,
    SURFACE_SECTIONS,
    StageError,
    StagePlan,
    compare_of,
    describe_stage,
    resolve_shown,
    resolve_surface,
    roles,
)
from tests.support.agent_monitors import add_run
from tests.support.compare_runs import run_with_members
from tests.support.documents import add_report
from tests.support.users import add_project, add_user, editor_access
from tests.support.workdir import add_live_run, put_file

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


@pytest.mark.parametrize(
    "stage",
    [
        _split("v", (_pane(_tab("map", "m")), 50), (_pane(_tab("home", "h")), 50)),
        _split(
            "h",
            (_pane(_tab("map", "m")), 50),
            (
                _split(
                    "v", (_pane(_tab("home", "h")), 60), (_pane(_tab("map", "l")), 40)
                ),
                50,
            ),
        ),
        _split("h", *[(_pane(_tab("map", str(i))), 25) for i in range(4)]),
    ],
    ids=["vertical split", "nested split", "four groups"],
)
def test_a_stage_other_than_a_row_of_up_to_three_groups_is_refused(stage: dict) -> None:
    with pytest.raises(ValidationError):
        _context(stage)


def test_a_repeated_surface_stays_in_its_first_group() -> None:
    stage = _context(
        _split(
            "h",
            (_pane(_tab("map", "a")), 50),
            (_pane(_tab("map", "a"), _tab("map", "b"), active=0), 50),
        )
    ).stage

    assert [[t.id for t in g.tabs] for g, _ in flat_groups(stage)] == [["a"], ["b"]]


def test_the_block_lists_every_group_and_every_kind(db: Session) -> None:
    project = add_project(db, add_user(db))
    report = add_report(db, project, "Costs")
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
                    _tab("home", "start", by_assistant=True),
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
        '- home "start", address home:start (placed by the assistant)',
        '- brand-new "z9", address brand-new:z9',
    ]
    assert view.line == "\n".join(expected)
    assert view.stage == context.stage


def test_a_kind_without_an_id_is_named_by_its_kind(db: Session) -> None:
    project = add_project(db, add_user(db))
    context = _context(_pane(_tab("home", "")), focused=1)

    view = describe_stage(db, project.id, context)

    assert '- home "home", address home: (shown)' in view.line


def test_a_report_of_another_project_is_left_out(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    foreign = add_report(db, add_project(db, user), "Elsewhere")
    context = _context(
        _pane(_tab("report", str(foreign.id)), _tab("map", "main")), focused=1
    )

    view = describe_stage(db, project.id, context)

    assert "Elsewhere" not in (view.line or "")
    assert "elsewhere" not in (view.line or "")
    assert "map" in (view.line or "")
    assert view.focused_report_id is None


def test_a_report_tab_that_is_no_uuid_is_left_out(db: Session) -> None:
    project = add_project(db, add_user(db))
    report = add_report(db, project, "Costs")

    view = describe_stage(
        db,
        project.id,
        _context(_pane(_tab("report", report.slug), _tab("map", "main")), focused=1),
    )

    assert "Costs" not in (view.line or "")
    assert view.focused_report_id is None


def test_the_focused_report_follows_the_focused_groups_shown_tab(db: Session) -> None:
    project = add_project(db, add_user(db))
    a = add_report(db, project, "A")
    b = add_report(db, project, "B")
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


def test_the_client_fixture_covers_exactly_the_server_surface_kinds() -> None:
    fixture = Path(__file__).parents[3] / "fixtures" / "stage_surface_kinds.json"

    assert set(json.loads(fixture.read_text())) == STAGE_SURFACE_KINDS


def test_an_unknown_surface_kind_is_refused_with_the_valid_kinds(db: Session) -> None:
    access = editor_access(add_project(db, add_user(db)))

    with pytest.raises(UnprocessableError, match="chart") as e:
        resolve_surface(db, access, "chart:x")

    assert all(kind in str(e.value) for kind in STAGE_SURFACE_KINDS)


@pytest.mark.parametrize("surface", ["library:", "activity:"])
def test_a_retired_surface_kind_is_refused(db: Session, surface: str) -> None:
    access = editor_access(add_project(db, add_user(db)))

    with pytest.raises(UnprocessableError, match="not a surface kind"):
        resolve_surface(db, access, surface)


def test_a_compare_tab_is_named_after_its_halves(db: Session) -> None:
    project = add_project(db, add_user(db))
    a = add_report(db, project, "A")
    compare = f"report:{a.id}|network:results%2Fbase.nc"

    view = describe_stage(
        db, project.id, _context(_pane(_tab("compare", compare)), focused=1)
    )

    assert (
        f'- compare "Compare \u00b7 A, base.nc", address '
        f"compare:report:{a.slug}|network:results%2Fbase.nc (shown)" in view.line
    )


def test_a_compare_resolves_each_half_and_refuses_a_nested_compare(db: Session) -> None:
    access = editor_access(add_project(db, add_user(db)))

    surface, _ = resolve_surface(db, access, "compare:map:a|home:h%20x")

    assert surface.id == "map:a|home:h%20x"
    with pytest.raises(UnprocessableError, match="compare"):
        resolve_surface(db, access, "compare:map:a|compare:map:b|map:c")
    with pytest.raises(UnprocessableError, match="No run"):
        resolve_surface(db, access, f"compare:map:a|run:{uuid.uuid4()}")


def test_a_compare_half_names_a_report_by_slug(db: Session) -> None:
    access = editor_access(add_project(db, add_user(db)))
    report = add_report(db, access.project, "Q3")

    surface, _ = resolve_surface(db, access, f"compare:report:{report.slug}|map:a")

    assert surface.id == f"report:{report.id}|map:a"
    with pytest.raises(UnprocessableError, match="cannot hold another compare"):
        resolve_surface(db, access, "compare:map:a|compare:map:b")


def test_a_compare_of_a_surface_with_itself_is_refused(db: Session) -> None:
    access = editor_access(add_project(db, add_user(db)))
    report = add_report(db, access.project, "Q3")

    with pytest.raises(UnprocessableError, match="two different"):
        resolve_surface(db, access, f"compare:report:{report.id}|report:{report.id}")
    with pytest.raises(StageError, match="two different"):
        compare_of(StageSurface(kind="map", id="a"), StageSurface(kind="map", id="a"))


def test_main_is_the_widest_unpinned_group_and_side_the_next() -> None:
    stage = _context(
        _split(
            "h",
            (_pane(_tab("home", "", pinned=True)), 40),
            (_pane(_tab("map", "a")), 30),
            (_pane(_tab("map", "b")), 30),
        )
    ).stage
    groups = [
        (g, c.size)
        for (g, _), c in zip(flat_groups(stage), stage.children, strict=True)
    ]

    main, side = roles(groups, {("home", "")})

    assert main is groups[1][0]
    assert side is groups[2][0]


def test_a_report_resolves_by_slug_or_id_to_its_id(db: Session) -> None:
    project = add_project(db, add_user(db))
    access = editor_access(project)
    report = add_report(db, project, "Q3")

    by_slug, name = resolve_surface(db, access, f"report:{report.slug}")
    by_id, _ = resolve_surface(db, access, f"report:{report.id}")

    assert by_slug.id == by_id.id == str(report.id)
    assert name == f"report {report.slug}"


def test_a_report_with_a_version_or_of_another_project_is_refused(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    access = editor_access(project)
    report = add_report(db, project, "Q3")
    foreign = add_report(db, add_project(db, user), "Elsewhere")

    with pytest.raises(UnprocessableError, match="@version"):
        resolve_surface(db, access, f"report:{report.slug}@2")
    with pytest.raises(NotFoundError):
        resolve_surface(db, access, f"report:{foreign.slug}")
    with pytest.raises(NotFoundError):
        resolve_surface(db, access, f"report:{foreign.id}")


def test_a_map_with_a_version_is_refused(db: Session) -> None:
    access = editor_access(add_project(db, add_user(db)))

    with pytest.raises(UnprocessableError, match="name the map without @version"):
        resolve_surface(db, access, f"map:{uuid.uuid4()}@3")


def _line_of(db: Session, tabs: list[dict], active: int = 0) -> str:
    project = add_project(db, add_user(db))
    context = _context(_pane(*tabs, active=active), focused=1)
    return describe_stage(db, project.id, context).line


def test_section_and_item_render_on_the_shown_tabs_line(db: Session) -> None:
    tab = {**_tab("network", "results/base.nc"), "section": "results", "item": "x.csv"}

    assert "(shown, open at #results/x.csv)" in _line_of(db, [tab])


def test_a_section_alone_renders(db: Session) -> None:
    tab = {**_tab("network", "results/base.nc"), "section": "results"}

    assert "(shown, open at #results)" in _line_of(db, [tab])


def test_an_item_without_a_section_is_ignored(db: Session) -> None:
    tab = {**_tab("network", "results/base.nc"), "item": "x.csv"}

    assert "open at" not in _line_of(db, [tab])


def test_a_hidden_tab_with_a_section_has_no_mark(db: Session) -> None:
    hidden = {**_tab("network", "results/base.nc"), "section": "results"}

    assert "open at" not in _line_of(db, [_tab("home", ""), hidden])


@pytest.mark.parametrize("item", ["a b", "a\nb", ""])
def test_an_item_with_prose_characters_is_refused(item: str) -> None:
    tab = {**_tab("network", "results/base.nc"), "section": "results", "item": item}

    with pytest.raises(ValidationError):
        _context(_pane(tab))


def test_the_section_lists_equal_the_client_fixture() -> None:
    fixture = Path(__file__).parents[3] / "fixtures" / "stage_sections.json"

    assert {k: list(v) for k, v in SURFACE_SECTIONS.items()} == json.loads(
        fixture.read_text()
    )


def test_a_bare_surface_resolves_as_before(db: Session) -> None:
    access = editor_access(add_project(db, add_user(db)))

    shown = resolve_shown(db, access, "network:a.nc")

    assert shown[:1] == resolve_surface(db, access, "network:a.nc")[:1]
    assert (shown.section, shown.item) == (None, None)


def test_a_section_without_an_item_resolves(db: Session) -> None:
    access = editor_access(add_project(db, add_user(db)))

    shown = resolve_shown(db, access, "network:results/a.nc#map")

    assert shown.surface == StageSurface(kind="network", id="results/a.nc")
    assert (shown.section, shown.item) == ("map", None)


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("network:a.nc#nope", ["'nope'", "results, map, tables"]),
        ("home:home#x", ["no sections"]),
        ("network:a.nc#map/x", ["'map'", "holds no figures", "run:<id>#compare"]),
    ],
)
def test_a_bad_section_or_item_is_refused_by_name(
    db: Session, text: str, words: list[str]
) -> None:
    access = editor_access(add_project(db, add_user(db)))

    with pytest.raises(UnprocessableError) as e:
        resolve_shown(db, access, text)

    assert all(w in str(e.value) for w in words)


def _run_with_members(db: Session):
    project = add_project(db, add_user(db))
    return editor_access(project), str(run_with_members(db, project).id)


def test_an_item_resolves_to_its_entry_id(db: Session) -> None:
    access, run_id = _run_with_members(db)
    figure = next(
        f for f in boards.board(db, access, "compare", run_id).figures if f.slug
    )

    shown = resolve_shown(db, access, f"run:{run_id}#compare/{figure.slug}")

    assert (shown.section, shown.item) == ("compare", figure.entry_id)


def test_an_unknown_item_lists_the_entries_on_the_board(db: Session) -> None:
    access, run_id = _run_with_members(db)
    figure = next(
        f for f in boards.board(db, access, "compare", run_id).figures if f.slug
    )

    with pytest.raises(NotFoundError, match="'nope'") as e:
        resolve_shown(db, access, f"run:{run_id}#compare/nope")

    assert figure.entry_id in str(e.value)


def test_a_hidden_item_must_be_placed_first(db: Session) -> None:
    access, run_id = _run_with_members(db)
    figure = next(
        f for f in boards.board(db, access, "compare", run_id).figures if f.slug
    )
    boards.remove_entry(db, access, "compare", run_id, figure.slug)

    with pytest.raises(UnprocessableError, match="place_charts") as e:
        resolve_shown(db, access, f"run:{run_id}#compare/{figure.slug}")

    assert figure.slug in str(e.value)


def test_a_run_inputs_item_goes_through_the_run_folder(db: Session) -> None:
    access = editor_access(add_project(db, add_user(db)))
    run = add_run(db, project=access.project, workflow="wf")
    access.project.model_id = "pypsa-eur"
    run.config_snapshot = "run:\n  name: test\n"
    db.commit()

    with pytest.raises(NotFoundError, match="'test'"):
        resolve_shown(db, access, f"run:{run.id}#inputs/regions")


def _plan(tab: dict) -> StagePlan:
    return StagePlan(_context(_pane(tab)).stage)


def test_a_section_change_on_a_tab_already_on_the_stage_is_a_switch() -> None:
    surface = StageSurface(kind="network", id="a.nc")
    plan = _plan({**_tab("network", "a.nc"), "section": "results"})

    plan.place(surface, "main", None, "map")

    assert plan.switched == {"network:a.nc"}
    assert plan.opened == []
    assert plan.lines[0].endswith("front tab of group 1, applies as the call ends.")
    assert " at #map " in plan.lines[0]


def test_a_background_tab_at_the_section_is_no_switch_and_shows_no_mark(
    db: Session,
) -> None:
    project = add_project(db, add_user(db))
    behind = {**_tab("network", "a.nc"), "section": "map"}
    context = _context(_pane(_tab("home", "h"), behind))
    plan = StagePlan(context.stage)

    plan.place(StageSurface(kind="network", id="a.nc"), "main", None, "map")

    assert plan.switched == set()
    assert "open at" not in (describe_stage(db, project.id, context).line or "")


@pytest.mark.parametrize("reported", ["map", None])
def test_the_reported_section_or_none_decides_a_switch(reported: str | None) -> None:
    surface = StageSurface(kind="network", id="a.nc")
    tab = _tab("network", "a.nc")
    plan = _plan({**tab, "section": reported} if reported else tab)

    plan.place(surface, "main", None, "map")

    assert plan.switched == (set() if reported == "map" else {"network:a.nc"})


def test_two_shows_of_one_tab_append_two_adds() -> None:
    surface = StageSurface(kind="network", id="a.nc")
    plan = _plan(_tab("network", "a.nc"))

    plan.place(surface, "main", None, "map")
    plan.place(surface, "main", None, "results", "x")

    assert [(a.section, a.item) for a in plan.adds] == [("map", None), ("results", "x")]
    assert " at #results/x " in plan.lines[1]


@pytest.fixture
def filed(store_env):
    db, _user, project = store_env
    put_file(project, "data/costs.csv", b"name,cost\nwind,1\nsolar,2\n")
    return db, project, editor_access(project)


@pytest.mark.parametrize("text", ["file:data/costs.csv", "file:./data//costs.csv"])
def test_a_file_resolves_to_its_normalized_path(filed, text: str) -> None:
    db, _project, access = filed

    surface, name = resolve_surface(db, access, text)

    assert surface == StageSurface(kind="file", id="data/costs.csv")
    assert name == "file costs.csv"


@pytest.mark.parametrize(
    "path", ["data/nope.csv", "data", "", "../costs.csv", "/etc/passwd", ".git/config"]
)
@pytest.mark.parametrize("live", [False, True], ids=["idle", "live"])
def test_a_path_the_project_cannot_have_is_refused(
    filed, path: str, *, live: bool
) -> None:
    db, project, access = filed
    if live and path == "data/nope.csv":
        pytest.skip("a live run's file is not on the hub yet")
    if live:
        add_live_run(db, project)

    with pytest.raises(UnprocessableError, match="No file"):
        resolve_surface(db, access, f"file:{path}")


def test_a_file_a_live_run_holds_back_resolves(filed) -> None:
    db, project, access = filed
    add_live_run(db, project)

    surface, _ = resolve_surface(db, access, "file:results/later.csv")

    assert surface == StageSurface(kind="file", id="results/later.csv")


def test_a_file_figure_resolves_to_its_entry_id(filed) -> None:
    db, _project, access = filed
    figure = boards.board(db, access, "figure", "data/costs.csv").figures[0]

    shown = resolve_shown(db, access, f"file:data/costs.csv#figure/{figure.slug}")

    assert (shown.section, shown.item) == ("figure", figure.entry_id)


@pytest.mark.parametrize(
    ("text", "error", "words"),
    [
        ("file:data/costs.csv#map", UnprocessableError, "figure"),
        ("file:data/costs.csv#figure/nope", NotFoundError, "'nope'"),
        ("file:data/nope.csv#figure/file-bars", UnprocessableError, "No file"),
    ],
)
def test_a_bad_file_address_is_refused_with_its_reason(
    filed, text: str, error: type[Exception], words: str
) -> None:
    db, _project, access = filed

    with pytest.raises(error, match=words):
        resolve_shown(db, access, text)


def test_the_block_names_an_open_file_tab_by_its_path(db: Session) -> None:
    project = add_project(db, add_user(db))
    tab = {**_tab("file", "data/costs.csv"), "section": "figure", "item": "file-bars"}

    view = describe_stage(db, project.id, _context(_pane(tab)))

    assert (
        '- file "costs.csv", address file:data/costs.csv '
        "(shown, open at #figure/file-bars)" in view.line
    )
