"""Chart tools: create_chart over the app's chart services, the short family
prose and the reference a kind's fields come from.
"""

import json
import string
import uuid
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
import pytest
import xarray as xr
from pydantic import ValidationError
from pydantic_ai import ModelRetry
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.agent import charts_tools, effects
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.events import ref_parts
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.errors import NetworkConvertingError, UnprocessableError
from pypsa_app.backend.models import (
    AgentMessage,
    Document,
    DocumentVersion,
    Project,
)
from pypsa_app.backend.schemas.address import Address
from pypsa_app.backend.schemas.agent import ChartPart, TablePart
from pypsa_app.backend.schemas.boards import (
    PlaceAddress,
    PlaceDefinition,
    PlaceEntry,
)
from pypsa_app.backend.schemas.chart_inputs import (
    CsvColumn,
    CsvDescription,
    RasterDescription,
    RasterValue,
)
from pypsa_app.backend.schemas.charts import (
    CHART_VARIANTS,
    MAX_MEMBERS,
    MAX_NETWORKS,
    ChartLint,
    ChartRenderResponse,
    Encoding,
    StatisticsChart,
    TableData,
)
from pypsa_app.backend.schemas.directive import cite_directive, definition_payload
from pypsa_app.backend.schemas.documents import ChartBody, TableBody
from pypsa_app.backend.schemas.tables import (
    FileTable,
    StatisticsTable,
    TableColumn,
    TableRenderResponse,
)
from pypsa_app.backend.services import pointers
from pypsa_app.backend.services.assistant.turn_types import ProjectDirInfo
from pypsa_app.backend.services.charts.definition import parse_definition, source_of
from pypsa_app.backend.services.charts.encoding import MAX_SERIES
from pypsa_app.backend.services.charts.limits import MAX_PANELS
from pypsa_app.backend.services.charts.recipes import NetworkSet, recipes
from pypsa_app.backend.services.documents import service as documents
from pypsa_app.backend.services.projects import files
from pypsa_app.backend.services.projects.file_state import FileState
from recordstats import METRICS
from tests.support.agent import (
    bare_deps,
    deps_for,
    run_context,
)
from tests.support.agent_services import stub_service
from tests.support.documents import add_report, table_body
from tests.support.networks import add_example_record
from tests.support.users import editor_access
from tests.support.workdir import put_file

RAW_GUIDE = TREE.family("charts")
CHART_GUIDE = charts_tools.instructions(run_context(bare_deps())) or ""
NETWORK_ID = "22222222-3333-4444-5555-666666666666"

NETWORK_RECIPES = recipes("network")


@pytest.fixture
def deps(engine_db) -> TurnDeps:
    deps = deps_for(engine_db)
    deps.project = ProjectDirInfo(
        project_id=str(deps.project_id),
        workflow_url="http://repo",
        workdir=f"/nonexistent/projects/{deps.project_id}",
    )
    # what a drawn chart's version names as the message that made it
    engine_db.add(
        AgentMessage(
            id=deps.message_id,
            session_id=deps.session_id,
            role="assistant",
            parts={},
        )
    )
    engine_db.commit()
    return deps


def _raw(**overrides: object) -> dict[str, Any]:
    """Return a definition as the model sends it: a plain object."""
    return {
        "source": "statistics",
        "form": "bar",
        "query": {"metric": "optimal_capacity"},
        "networks": [NETWORK_ID],
        **overrides,
    }


def _definition(**overrides: object) -> StatisticsChart:
    return StatisticsChart.model_validate(_raw(**overrides))


def _rendered() -> ChartRenderResponse:
    return ChartRenderResponse(
        definition=_definition(),
        data=TableData(
            columns=["carrier", "value"],
            rows=[["wind", 1.0], ["solar", 2.0], ["gas", 3.0]],
            encoding=Encoding(x="carrier"),
        ),
        unit="GW",
        networks=[],
        title="Capacity",
        lint=ChartLint(
            x="carrier",
            series=None,
            series_count=0,
            points=3,
            unit="GW",
            notes=[],
            facet=None,
            panels=1,
        ),
    )


async def test_create_chart_renders_the_definition_and_drops_the_data(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    render = stub_service(
        monkeypatch, charts_tools, "render_chart_written", returns=_rendered()
    )
    result = await charts_tools.create_chart(run_context(deps), _raw())

    _db, project, passed = render.args
    assert project.id == deps.project_id
    assert passed == _definition()
    assert set(result) == {
        "address",
        "definition",
        "directive",
        "title",
        "lint",
        "project_id",
    }
    assert result["definition"] == definition_payload(_rendered().definition)
    assert result["definition"]["query"] == {"metric": "optimal_capacity"}
    assert result["title"] == "Optimal capacity"
    assert result["lint"]["unit"] == "GW"
    assert result["lint"]["sample"] == {
        "columns": ["carrier", "value"],
        "rows": [["wind", 1.0], ["solar", 2.0], ["gas", 3.0]],
        "total": 3,
    }
    assert result["project_id"] == str(deps.project_id)


async def test_create_chart_accepts_a_compare_definition(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    render = stub_service(
        monkeypatch, charts_tools, "render_chart_written", returns=_rendered()
    )
    raw = {"source": "compare", "networks": [NETWORK_ID, "b"], "form": "delta"}

    result = await charts_tools.create_chart(run_context(deps), raw)

    assert render.args[2] == parse_definition(raw)
    assert "error" not in result


@pytest.mark.parametrize("tool", ["create_chart", "adjust_chart"])
async def test_chart_of_a_converting_network_returns_only_the_error_sentence(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    refusal = NetworkConvertingError(NETWORK_ID)
    stub_service(monkeypatch, charts_tools, "render_chart_written", raises=refusal)
    ctx = run_context(deps)

    if tool == "create_chart":
        result = await charts_tools.create_chart(ctx, _raw())
    else:
        # A caption spares the read of the chart the address names.
        result = await charts_tools.adjust_chart(
            ctx, f"chart:{uuid4()}", _raw(), caption="c"
        )

    assert result == {"error": str(refusal)}


async def test_create_chart_refuses_an_unknown_source_and_names_the_kinds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    render = stub_service(
        monkeypatch, charts_tools, "render_chart_written", returns=_rendered()
    )

    with pytest.raises(ModelRetry) as refused:
        await charts_tools.create_chart(run_context(bare_deps()), _raw(source="pie"))

    assert not render.called
    assert "source must be one of statistics, compare" in refused.value.message
    assert "'pie'" in refused.value.message


async def test_create_chart_refusal_names_the_field_and_points_at_the_reference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    render = stub_service(
        monkeypatch, charts_tools, "render_chart_written", returns=_rendered()
    )

    with pytest.raises(ModelRetry) as refused:
        await charts_tools.create_chart(
            run_context(bare_deps()), _raw(query={"metric": "nope"}, stacked=True)
        )

    assert not render.called
    lines = refused.value.message.splitlines()
    assert lines[0].startswith("query.metric: Input should be")
    assert "stacked: Extra inputs are not permitted" in lines
    assert lines[-1].startswith('`chart_reference` with "statistics" lists')


async def test_a_rule_of_the_kind_is_refused_with_its_own_words() -> None:
    with pytest.raises(ModelRetry) as refused:
        await charts_tools.create_chart(
            run_context(bare_deps()),
            _raw(form="heatmap", query={"metric": "prices"}, facet="carrier"),
        )

    assert "form 'heatmap' draws no facets" in refused.value.message


async def test_create_chart_refusal_is_a_tool_error(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    detail = (
        "capacity_factor cannot be summed across components; "
        "filter components down to one, or set groupby=false"
    )
    stub_service(
        monkeypatch,
        charts_tools,
        "render_chart_written",
        raises=UnprocessableError(detail),
    )

    result = await charts_tools.create_chart(run_context(deps), _raw())

    assert result == {"error": detail}


def _charts(db, deps: TurnDeps) -> list[Document]:
    db.expire_all()
    return list(db.scalars(select(Document).where(Document.kind == "chart")))


async def test_create_chart_stores_one_unlisted_chart_pinned_by_its_part(
    engine_db, deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(monkeypatch, charts_tools, "render_chart_written", returns=_rendered())

    result = await charts_tools.create_chart(run_context(deps), _raw())

    [document] = _charts(engine_db, deps)
    assert document.project_id == deps.project_id
    assert document.listed is False
    [version] = engine_db.scalars(select(DocumentVersion))
    assert (version.number, version.message_id) == (1, deps.message_id)
    assert result["address"] == f"chart:{document.id}@1"
    assert result["directive"] == f'::chart{{address="chart:{document.id}"}}'

    chart = effects.of(charts_tools.toolset.tools["create_chart"].tool_def)
    (ref,) = ref_parts(chart, result)
    assert ref.part == ChartPart(
        type="chart",
        project_id=deps.project_id,
        address=f"chart:{document.id}@1",
        title="Optimal capacity",
    )
    assert ref_parts(chart, {"error": "x"}) == []


async def test_a_title_names_the_chart(
    engine_db, deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(monkeypatch, charts_tools, "render_chart_written", returns=_rendered())

    result = await charts_tools.create_chart(run_context(deps), _raw(), "  Wind  ")

    [document] = _charts(engine_db, deps)
    assert (document.name, result["title"]) == ("Wind", "Wind")


async def test_a_definition_that_does_not_render_stores_nothing(
    engine_db, deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        charts_tools,
        "render_chart_written",
        raises=UnprocessableError("no series named 'x'"),
    )

    result = await charts_tools.create_chart(run_context(deps), _raw())

    assert result == {"error": "no series named 'x'"}
    assert _charts(engine_db, deps) == []


async def test_drawing_writes_documents_and_adds_nothing_to_the_change_card(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(monkeypatch, charts_tools, "render_chart_written", returns=_rendered())

    await charts_tools.create_chart(run_context(deps), _raw())

    declared = effects.of(charts_tools.toolset.tools["create_chart"].tool_def)
    assert declared.touches == ("documents",)
    assert deps.turn_changes.is_empty()


def test_the_chart_tools_take_a_definition_as_a_plain_object() -> None:
    schema = charts_tools.toolset.tools["create_chart"].tool_def.parameters_json_schema

    assert set(schema["required"]) == {"definition"}
    assert schema["properties"]["definition"]["type"] == "object"
    assert "$defs" not in schema
    items = charts_tools.toolset.tools["place_charts"].tool_def.parameters_json_schema
    assert items["properties"]["items"]["items"]["type"] == "object"
    assert "$defs" not in items


def test_the_chart_tools_stay_small_in_the_prompt() -> None:
    """No chart definition schema is in a tool, a kind's fields come on request.

    A table's definition is typed, so `create_table` has its own bound.
    """
    sent = {
        name: len(tool.tool_def.description or "")
        + len(json.dumps(tool.tool_def.parameters_json_schema))
        for name, tool in charts_tools.toolset.tools.items()
    }

    assert sent.pop("create_table") < 7_200
    assert sum(sent.values()) < 8_000


def test_instructions_render_the_kinds_and_figures_into_the_family_text() -> None:
    expected = string.Template(RAW_GUIDE).substitute(
        kinds=charts_tools.kinds(),
        figures=charts_tools.figures(),
    )

    assert CHART_GUIDE == expected
    assert RAW_GUIDE.count("$kinds") == 1
    assert RAW_GUIDE.count("$figures") == 1
    assert "$kinds" not in CHART_GUIDE
    assert "\n\n\n" not in CHART_GUIDE


def test_kinds_lists_every_variant_in_order_on_one_line() -> None:
    lines = charts_tools.kinds().split("\n")

    assert [line.split(":")[0] for line in lines] == [
        f"- {source_of(v)}" for v in CHART_VARIANTS
    ]
    for line, variant in zip(lines, CHART_VARIANTS, strict=True):
        assert line.endswith((variant.__doc__ or "").strip().splitlines()[0])
        assert len(line) < 120


def test_the_family_text_names_no_form_field_or_limit() -> None:
    """What a kind accepts is the reference's to say, one kind at a time."""
    for word in ("duration_curve", "stacked_bar", "groupby", "merge_chains", "bbox"):
        assert word not in CHART_GUIDE, word
    for r in recipes("networks"):
        assert r.slug not in CHART_GUIDE, r.slug
    assert f"{MAX_SERIES} series" not in CHART_GUIDE
    assert len(CHART_GUIDE) < 7_000
    assert "`chart_reference`" in CHART_GUIDE


async def test_chart_reference_returns_each_kinds_forms_and_query_fields() -> None:
    for variant in CHART_VARIANTS:
        source = source_of(variant)
        text = await charts_tools.chart_reference(run_context(bare_deps()), source)
        assert isinstance(text, str)
        assert text.startswith(f"## {source}\n")
        assert variant.DESCRIPTION in text
        for form in variant.FORMS:
            assert f"| `{form}`" in text, (source, form)
        for field in variant.model_fields["query"].annotation.model_fields:
            assert f"| `{field}` |" in text, (source, field)
        others = [source_of(v) for v in CHART_VARIANTS if v is not variant]
        assert not any(f"## {other}\n" in text for other in others)


def test_the_statistics_reference_states_the_encoding_rule_and_its_remedies() -> None:
    text = " ".join(charts_tools.reference_text("statistics").split())

    assert "x is the time column" in text
    assert "set groupby to false" in text
    assert "component is not a valid groupby value" in text
    assert "add component to groupby" not in text
    for word in ("Facet", "Fold", "Marks", "bus_carrier", "duration_curve"):
        assert word in text, word


def test_the_limits_come_with_the_kinds_that_draw_series() -> None:
    limits = charts_tools.limits()
    intensive = ", ".join(
        sorted(name for name, spec in METRICS.items() if not spec.additive)
    )

    assert f"at most {MAX_SERIES} series" in limits
    assert f"at most {MAX_PANELS} panels" in limits
    assert f"at most {MAX_NETWORKS} networks on one chart" in limits
    assert f"({MAX_MEMBERS} members on compare)" in limits
    assert f"cannot be summed across components: {intensive}" in limits
    assert intensive == "capacity_factor, market_value, prices"
    for kind in ("statistics", "compare", "table"):
        assert charts_tools.reference_text(kind).endswith(limits)
    assert limits not in charts_tools.reference_text("sankey")


def test_a_kinds_reference_carries_its_recipes_as_ready_definitions() -> None:
    text = charts_tools.reference_text("statistics")
    assert (
        "- capacity-mix: what the system built: capacity by carrier, one bar per "
        "network: source=statistics form=stacked_bar "
        'query={"metric":"optimal_capacity","groupby":["carrier"]}'
    ) in text
    assert "Ready definitions of this kind; add the networks:" in text
    for r in recipes("networks"):
        source = r.build(NetworkSet(("a", "b"))).source
        assert f"- {r.slug}: {r.role}: source={source} " in (
            charts_tools.reference_text(source)
        ), r.slug
    assert "Ready definitions" not in charts_tools.reference_text("sankey")


def test_the_file_kinds_reference_carries_the_file_rules() -> None:
    for kind in ("grid", "geometry", "table"):
        text = charts_tools.reference_text(kind)
        assert "`describe_file`" in text
        for word in ("GeoTIFF", "band", "classes", "window", "join"):
            assert word in text, (kind, word)
    assert "describe_file" not in charts_tools.reference_text("sankey")


def test_style_and_the_patch_have_a_reference_of_their_own() -> None:
    style = charts_tools.reference_text("style")
    patch = charts_tools.reference_text("echarts")

    assert style.startswith("## style\n")
    assert "style sets presentation, never content" in " ".join(style.split())
    assert "| `colors` |" in style
    assert patch.startswith("## echarts patch\n")
    assert "Refused outright" in patch
    assert "| `colors` |" not in charts_tools.reference_text("statistics")


async def test_chart_reference_refuses_an_unknown_kind_with_the_kinds() -> None:
    result = await charts_tools.chart_reference(run_context(bare_deps()), "pie")

    assert isinstance(result, dict)
    assert "no chart kind 'pie'" in result["error"]
    for variant in CHART_VARIANTS:
        assert source_of(variant) in result["error"]
    assert "style, echarts" in result["error"]


def test_the_markdown_keeps_no_hand_list_of_the_catalog() -> None:
    for word in (
        "sankey",
        "cost_treemap",
        "capacity_map",
        "conversion_graph",
        "capacity_factor",
        "market_value",
        "24 series",
        "9 panels",
        "list_chart_sources",
        *(entry.slug for entry in NETWORK_RECIPES),
    ):
        assert word not in RAW_GUIDE, word
    assert "schema carries that compatibility table" not in RAW_GUIDE


def _draws(monkeypatch: pytest.MonkeyPatch, **overrides: object) -> None:
    """Answer the next drawing with `_raw(**overrides)`."""
    rendered = _rendered().model_copy(update={"definition": _definition(**overrides)})
    stub_service(monkeypatch, charts_tools, "render_chart_written", returns=rendered)


def _access(db, deps: TurnDeps):
    return editor_access(db.get(Project, deps.project_id))


def _versions(db) -> list[tuple[uuid.UUID, int]]:
    db.expire_all()
    rows = db.scalars(select(DocumentVersion))
    return sorted((v.document_id, v.number) for v in rows)


async def test_refining_a_chat_chart_leaves_the_first_message_its_version(
    engine_db, deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _draws(monkeypatch)
    drawn = await charts_tools.create_chart(run_context(deps), _raw())
    _draws(monkeypatch, form="line")

    refined = await charts_tools.adjust_chart(
        run_context(deps), drawn["address"], _raw(form="line")
    )

    [document] = _charts(engine_db, deps)
    assert refined["address"] == f"chart:{document.id}@2"
    assert refined["directive"] == f'::chart{{address="chart:{document.id}"}}'
    assert refined["definition"]["form"] == "line"
    assert (refined["copied"], refined["uses"]) == (False, [])
    assert refined["lint"]["sample"]["total"] == 3
    access = _access(engine_db, deps)
    first = pointers.resolve_chart(engine_db, access, drawn["address"])
    assert first.definition.form == "bar"
    declared = effects.of(charts_tools.toolset.tools["adjust_chart"].tool_def)
    assert declared.touches == ("boards", "documents")
    (ref,) = ref_parts(declared, refined)
    assert ref.part == ChartPart(
        type="chart",
        project_id=deps.project_id,
        address=f"chart:{document.id}@2",
        title="Optimal capacity",
    )
    assert deps.turn_changes.is_empty()


@pytest.mark.parametrize(("caption", "kept"), [(None, "Before."), ("After.", "After.")])
async def test_an_omitted_caption_keeps_the_current_one(
    engine_db,
    deps: TurnDeps,
    monkeypatch: pytest.MonkeyPatch,
    caption: str | None,
    kept: str,
) -> None:
    _draws(monkeypatch, form="line")
    access = _access(engine_db, deps)
    body = ChartBody(definition=_definition(), caption="Before.")
    chart = documents.create(engine_db, access, "chart", None, body, listed=False)

    await charts_tools.adjust_chart(
        run_context(deps), chart.address, _raw(form="line"), caption
    )

    assert pointers.resolve_chart(engine_db, access, chart.address).caption == kept


async def test_an_omitted_caption_is_not_taken_from_a_report_line(
    engine_db, deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _draws(monkeypatch, form="line")
    access = _access(engine_db, deps)
    body = ChartBody(definition=_definition(), caption="Before.")
    chart = documents.create(engine_db, access, "chart", None, body, listed=False)
    line = cite_directive(chart.address, "c0", {"caption": "Report only."})
    project = engine_db.get(Project, deps.project_id)
    report = add_report(engine_db, project, "Costs", line)

    await charts_tools.adjust_chart(
        run_context(deps), f"{report.address}#charts/c0", _raw(form="line")
    )

    assert pointers.resolve_chart(engine_db, access, chart.address).caption == "Before."


@pytest.mark.parametrize("only_here", [False, True])
@pytest.mark.parametrize("cited", ["chart", "pin", "slot"])
async def test_a_new_caption_replaces_the_one_of_the_adjusted_report_line(
    engine_db,
    deps: TurnDeps,
    monkeypatch: pytest.MonkeyPatch,
    cited: str,
    *,
    only_here: bool,
) -> None:
    access = _access(engine_db, deps)
    record = add_example_record(access.project, "networks/base.record")
    _draws(monkeypatch, form="line", networks=[record])
    address = f"network:{record}#results/balance-horizon"
    if cited != "slot":
        body = ChartBody(definition=_definition(), caption="Before.")
        chart = documents.create(engine_db, access, "chart", None, body).address
        address = f"{chart}@1" if cited == "pin" else chart
    frame = {"title": "Mine", "caption": "Old."}
    markdown = cite_directive(address, "c0", frame)
    project = engine_db.get(Project, deps.project_id)
    report = add_report(engine_db, project, "Costs", markdown)
    line = f"{report.address}#charts/c0"

    adjusted = await charts_tools.adjust_chart(
        run_context(deps),
        line,
        _raw(form="line"),
        "New.",
        scope=line if only_here else "everywhere",
    )

    assert "error" not in adjusted, adjusted
    shown = pointers.resolve_chart(engine_db, access, line)
    assert (shown.title, shown.caption, shown.frame) == (
        "Mine",
        "New.",
        {"title": "Mine"},
    )
    assert shown.definition.form == "line"
    assert deps.turn_changes.documents[report.id] == "edited"


async def test_a_slot_whose_caption_was_cleared_stays_without_one(
    engine_db, deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    access = _access(engine_db, deps)
    record = add_example_record(access.project, "networks/base.record")
    _draws(monkeypatch, form="line", networks=[record])
    slot = f"network:{record}#results/balance-horizon"
    await charts_tools.adjust_chart(run_context(deps), slot, _raw(form="line"), "")

    await charts_tools.adjust_chart(run_context(deps), slot, _raw(form="line"))

    chart = pointers.resolve_chart(engine_db, access, slot).address
    assert not pointers.resolve_chart(engine_db, access, chart).caption


async def test_adjust_chart_names_the_other_uses_and_notes_the_shared_chart(
    engine_db, deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _draws(monkeypatch)
    drawn = await charts_tools.create_chart(run_context(deps), _raw())
    _draws(monkeypatch, form="line")
    [document] = _charts(engine_db, deps)
    project = engine_db.get(Project, deps.project_id)
    line = cite_directive(f"chart:{document.id}", "c0")
    report = add_report(engine_db, project, "Costs", line)

    adjusted = await charts_tools.adjust_chart(
        run_context(deps), f"chart:{document.id}", _raw(form="line")
    )

    assert drawn["address"] != adjusted["address"]
    assert adjusted["uses"] == [
        {
            "holder": "report",
            "address": f"{report.address}#charts/c0",
            "title": "Costs",
            "pinned": False,
        }
    ]
    assert deps.turn_changes.documents == {document.id: "edited"}


async def test_only_here_notes_the_copy_and_the_repointed_report(
    engine_db, deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _draws(monkeypatch)
    await charts_tools.create_chart(run_context(deps), _raw())
    _draws(monkeypatch, form="line")
    [document] = _charts(engine_db, deps)
    project = engine_db.get(Project, deps.project_id)
    line = cite_directive(f"chart:{document.id}", "c0")
    report = add_report(engine_db, project, "Costs", line)

    adjusted = await charts_tools.adjust_chart(
        run_context(deps),
        f"chart:{document.id}",
        _raw(form="line"),
        scope=f"{report.address}#charts/c0",
    )

    copy = uuid.UUID(Address.parse(adjusted["address"]).id)
    assert adjusted["copied"] is True
    assert copy != document.id
    assert deps.turn_changes.documents == {copy: "created", report.id: "edited"}


@pytest.mark.parametrize("scope", ["here", "chart:nothing", ""])
async def test_a_scope_that_is_no_place_is_refused_and_says_what_scope_takes(
    engine_db, deps: TurnDeps, monkeypatch: pytest.MonkeyPatch, scope: str
) -> None:
    _draws(monkeypatch)
    drawn = await charts_tools.create_chart(run_context(deps), _raw())
    _draws(monkeypatch, form="line")
    before = _versions(engine_db)

    result = await charts_tools.adjust_chart(
        run_context(deps), drawn["address"], _raw(form="line"), scope=scope
    )

    assert '"everywhere"' in result["error"]
    assert _versions(engine_db) == before


async def test_a_refused_drawing_changes_nothing(
    engine_db, deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _draws(monkeypatch)
    drawn = await charts_tools.create_chart(run_context(deps), _raw())
    _draws(monkeypatch, form="line")
    before = _versions(engine_db)
    stub_service(
        monkeypatch,
        charts_tools,
        "render_chart_written",
        raises=UnprocessableError("no series named 'x'"),
    )

    result = await charts_tools.adjust_chart(
        run_context(deps), drawn["address"], _raw(form="line")
    )

    assert result == {"error": "no series named 'x'"}
    assert _versions(engine_db) == before


def test_chart_guide_states_definitions_and_the_directive_contract() -> None:
    text = " ".join(CHART_GUIDE.split())
    assert "A chart is a definition, never a script or an option" in text
    assert "directive cites the stored chart" in text
    assert "frame attrs" in text


async def test_place_charts_declares_its_resources_and_the_chart_ref_part() -> None:
    from pypsa_app.backend.schemas.agent import ChartRefPart

    tool = charts_tools.toolset.tools["place_charts"].tool_def
    declared = effects.of(tool)

    assert declared.touches == ("boards", "documents")
    assert declared.part is ChartRefPart


def test_figures_lists_one_line_per_catalogue_entry_in_order() -> None:
    lines = charts_tools.figures().split("\n")

    assert [line.split(":")[0] for line in lines] == [
        f"- {e.slug}" for e in NETWORK_RECIPES
    ]
    first = NETWORK_RECIPES[0]
    assert lines[0] == f"- {first.slug}: {first.title}. {first.role}"


def test_the_family_text_carries_the_slugs_and_the_figure_rule() -> None:
    text = " ".join(CHART_GUIDE.split()).lower()

    for entry in NETWORK_RECIPES:
        assert f"- {entry.slug}: " in CHART_GUIDE
    assert "$figures" not in CHART_GUIDE
    for anchor in (
        "at most one unasked figure",
        "already pointed at",
        "scoping",
        "asked for no figures",
    ):
        assert anchor in text, anchor


def test_the_family_text_explains_the_adjust_loop() -> None:
    text = " ".join(CHART_GUIDE.split())

    for anchor in (
        "`read_chart`",
        "keeping its style and echarts",
        'Adjust the chart "<title>" (chart <address>): <text>',
        "(chart <address>, scope <place>)",
        "`adjust_chart` on its address",
        "do not draw it again",
        "which of those places changed",
        "citing its address",
    ):
        assert anchor in text, anchor


async def test_place_charts_refusal_names_the_item_and_places_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pypsa_app.backend.services import boards

    stub = stub_service(monkeypatch, boards, "place_charts", returns=[])
    cases = [
        ([{"definition": _raw()}, {"caption": "x"}], "item 1: give a `definition`"),
        ([{"definition": _raw(source="pie")}], "item 0: definition.source must be"),
        ([{"definition": _raw(form="pie")}], "item 0: definition.form: Input should"),
        ([{"definition": _raw(), "note": "x"}], "item 0: note: Extra inputs"),
        ([{"entry": ""}], "item 0: entry: String should have at least 1"),
        ([{"address": ""}], "item 0: address: String should have at least 1"),
        ([{"address": "chart:x", "caption": "c"}], "item 0: caption: Extra inputs"),
    ]
    for items, expected in cases:
        with pytest.raises(ModelRetry) as refused:
            await charts_tools.place_charts(
                run_context(bare_deps()), items, network="n"
            )
        assert expected in refused.value.message, refused.value.message
    assert stub.calls == []


async def test_a_model_stuck_on_a_definition_runs_into_the_retry_cap() -> None:
    from pydantic_ai import Agent
    from pydantic_ai.exceptions import UnexpectedModelBehavior
    from pydantic_ai.messages import ModelResponse, ToolCallPart
    from pydantic_ai.models.function import FunctionModel

    calls = 0

    def always_pie(*_: object) -> ModelResponse:
        nonlocal calls
        calls += 1
        args = {"definition": _raw(source="pie")}
        return ModelResponse(parts=[ToolCallPart("create_chart", args)])

    agent = Agent(
        FunctionModel(always_pie), deps_type=TurnDeps, toolsets=[charts_tools.toolset]
    )
    with pytest.raises(UnexpectedModelBehavior, match="max retries count of 3"):
        await agent.run("draw", deps=bare_deps())
    assert calls == 4


async def test_place_charts_entry_item_returns_the_placed_shape(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.schemas.agent import ChartRefPart
    from pypsa_app.backend.schemas.boards import PlacedEntry
    from pypsa_app.backend.services import boards

    placed = [
        PlacedEntry(
            entry_id="emissions",
            title="Emissions",
            gist=None,
            origin="catalogue",
            existing=True,
        )
    ]
    stub = stub_service(monkeypatch, boards, "place_charts", returns=placed)
    result = await charts_tools.place_charts(
        run_context(deps), [{"entry": "emissions"}], network="results/base.record"
    )

    assert stub.args[4] == [PlaceEntry(entry="emissions")]
    assert result["placed"][0]["entry_id"] == "emissions"
    assert result["placed"][0]["existing"] is True
    declared = effects.of(charts_tools.toolset.tools["place_charts"].tool_def)
    assert declared.touches == ("boards", "documents")
    parts = ref_parts(declared, result)
    assert [type(p.part) for p in parts] == [ChartRefPart]


async def test_place_charts_takes_an_address_item(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.services import boards

    stub = stub_service(monkeypatch, boards, "place_charts", returns=[])
    address = f"chart:{uuid4()}"

    await charts_tools.place_charts(
        run_context(deps), [{"address": address}], network="results/base.record"
    )

    assert stub.args[4] == [PlaceAddress(address=address)]


async def test_place_charts_notes_the_documents_it_wrote(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.schemas.boards import PlacedEntry, RowChange
    from pypsa_app.backend.services import boards

    made, shown = uuid.uuid4(), uuid.uuid4()
    row = RowChange(entry_id=uuid.uuid4(), before=None, after=made, made=True)
    placed = [
        PlacedEntry(
            entry_id=name,
            title=name,
            gist=None,
            origin="asked",
            existing=existing,
            document_id=document_id,
            document=document,
            row=change,
        )
        for name, existing, document_id, document, change in (
            ("a", False, made, "created", row),
            ("b", True, shown, None, None),
        )
    ]
    stub_service(monkeypatch, boards, "place_charts", returns=placed)

    result = await charts_tools.place_charts(
        run_context(deps), [{"entry": "a"}], network="results/base.record"
    )

    assert deps.turn_changes.documents == {made: "created"}
    assert deps.turn_changes.rows == [row]
    assert "row" not in result["placed"][0]
    declared = effects.of(charts_tools.toolset.tools["place_charts"].tool_def)
    parts = ref_parts(declared, result)
    assert [p.part.document_id for p in parts] == [made, shown]


async def test_place_charts_returns_the_placed_entries_and_one_part_each(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.schemas.agent import ChartRefPart
    from pypsa_app.backend.schemas.boards import PlacedEntry
    from pypsa_app.backend.services import boards

    placed = [
        PlacedEntry(
            entry_id=f"e{i}", title=f"T{i}", gist=None, origin="asked", existing=i == 1
        )
        for i in range(2)
    ]
    stub = stub_service(monkeypatch, boards, "place_charts", returns=placed)
    items = [
        PlaceDefinition(definition=_definition(), caption="why"),
        PlaceDefinition(definition=_definition()),
    ]

    result = await charts_tools.place_charts(
        run_context(deps),
        [{"definition": _raw(), "caption": "why"}, {"definition": _raw()}],
        network="results/base.record",
    )

    assert stub.args[2:5] == ("results", "results/base.record", items)
    assert stub.args[5] == deps.message_id
    assert [p["entry_id"] for p in result["placed"]] == ["e0", "e1"]
    assert result["placed"][1]["existing"] is True
    assert result["placed"][0]["address"] == {
        "surface": "network:results/base.record",
        "section": "results",
        "item": "e0",
    }
    assert result["placed"][0]["project_id"] == deps.project.project_id
    declared = effects.of(charts_tools.toolset.tools["place_charts"].tool_def)
    parts = ref_parts(declared, result)
    assert [type(p.part) for p in parts] == [ChartRefPart, ChartRefPart]
    assert [p.part.address.item for p in parts] == ["e0", "e1"]


async def test_place_charts_refusal_is_an_error_with_no_part(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.services import boards

    stub_service(
        monkeypatch,
        boards,
        "place_charts",
        raises=UnprocessableError("bad item"),
    )

    result = await charts_tools.place_charts(
        run_context(deps), [{"definition": _raw()}], network="n"
    )

    assert "error" in result
    declared = effects.of(charts_tools.toolset.tools["place_charts"].tool_def)
    assert ref_parts(declared, result) == []


async def test_place_charts_on_a_compare_carries_the_compare_scope(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.schemas.boards import PlacedEntry
    from pypsa_app.backend.services import boards

    placed = [
        PlacedEntry(entry_id="e0", title="T", gist=None, origin="asked", existing=False)
    ]
    stub = stub_service(monkeypatch, boards, "place_charts", returns=placed)
    run_id = "11111111-2222-3333-4444-555555555555"
    items = [PlaceDefinition(definition=_definition())]

    result = await charts_tools.place_charts(
        run_context(deps), [{"definition": _raw()}], compare=run_id.upper()
    )

    assert stub.args[2:5] == ("compare", run_id, items)
    assert result["placed"][0]["address"]["surface"] == f"run:{run_id}"
    declared = effects.of(charts_tools.toolset.tools["place_charts"].tool_def)
    (part,) = ref_parts(declared, result)
    assert str(part.part.address) == f"run:{run_id}#compare/e0"


async def test_place_charts_refuses_a_statistics_definition_on_compare(
    engine_db, deps: TurnDeps, project_row
) -> None:
    import uuid

    from tests.support.agent_monitors import add_run

    run = add_run(engine_db, project=project_row, run_id=uuid.uuid4())

    result = await charts_tools.place_charts(
        run_context(deps),
        [{"definition": _raw()}],
        compare=str(run.id),
    )

    assert "error" in result
    declared = effects.of(charts_tools.toolset.tools["place_charts"].tool_def)
    assert ref_parts(declared, result) == []


@pytest.mark.parametrize(
    "targets",
    [
        {},
        {"network": "n", "inputs": "test"},
        {
            "inputs": "test",
            "compare": "11111111-2222-3333-4444-555555555555",
        },
    ],
)
async def test_place_charts_needs_exactly_one_target(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch, targets: dict[str, Any]
) -> None:
    from pypsa_app.backend.services import boards

    stub = stub_service(monkeypatch, boards, "place_charts", returns=[])

    result = await charts_tools.place_charts(
        run_context(deps), [{"definition": _raw()}], **targets
    )

    assert result == {"error": "give exactly one of network, compare, inputs and file"}
    assert stub.calls == []


def test_place_charts_no_longer_accepts_a_map_target() -> None:
    schema = charts_tools.toolset.tools["place_charts"].tool_def.parameters_json_schema

    assert "map" not in schema["properties"]
    assert set(schema["properties"]) == {
        "items",
        "network",
        "compare",
        "inputs",
        "file",
    }


_FILE_DEFINITION = {"source": "grid", "query": {}, "files": ["cutouts/wind.nc"]}


@pytest.mark.parametrize(
    ("state", "hint"),
    [
        ("live", "wait for the run"),
        ("missing", "unavailable"),
    ],
)
async def test_create_chart_on_an_unservable_file_returns_state_and_hint(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch, state: str, hint: str
) -> None:
    cls, detail = files.STATE_ERRORS[state]
    error = cls(f"{detail}: cutouts/wind.nc")
    error.file_state = FileState("cutouts/wind.nc", state, size=5)
    stub_service(monkeypatch, charts_tools, "render_chart_written", raises=error)

    result = await charts_tools.create_chart(run_context(deps), _FILE_DEFINITION)

    assert (result["state"], result["path"]) == (state, "cutouts/wind.nc")
    assert hint in result["hint"]
    assert "cutouts/wind.nc" in result["error"]


async def test_create_chart_caps_and_cuts_the_series_names(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    drawn = _rendered()
    names = ["s" * 300, *(f"s{i}" for i in range(24))]
    lint = drawn.lint.model_copy(
        update={"series_count": 25, "series_names": names, "notes": ["kept"]}
    )
    stub_service(
        monkeypatch,
        charts_tools,
        "render_chart_written",
        returns=drawn.model_copy(update={"lint": lint}),
    )

    result = await charts_tools.create_chart(run_context(deps), _raw())

    assert result["lint"]["series_names"] == ["s" * 199 + "\u2026", *names[1:24]]
    assert result["lint"]["series_count"] == 25
    assert result["lint"]["notes"] == [
        "kept",
        "Showing the first 24 of 25 series names.",
    ]


async def test_create_chart_cuts_a_long_unit_and_note(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    drawn = _rendered()
    lint = drawn.lint.model_copy(update={"unit": "u" * 5000, "notes": ["n" * 5000]})
    stub_service(
        monkeypatch,
        charts_tools,
        "render_chart_written",
        returns=drawn.model_copy(update={"lint": lint}),
    )

    result = await charts_tools.create_chart(run_context(deps), _raw())

    assert result["lint"]["unit"] == "u" * 199 + "…"
    assert result["lint"]["notes"] == ["n" * 999 + "…"]


async def test_describe_file_returns_the_description(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    description = CsvDescription(
        columns=[CsvColumn(name="a", dtype="int")], rows=1, sample=[{"a": 1}]
    )
    stub_service(monkeypatch, charts_tools, "describe_input", returns=description)

    result = await charts_tools.describe_file(run_context(deps), "data/a.csv")

    assert result["kind"] == "csv"
    assert result["rows"] == 1


async def test_describe_file_on_a_tif_returns_the_raster_kind(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    description = RasterDescription(
        bands=1,
        dtype="uint8",
        crs="EPSG:3035",
        width=4,
        height=3,
        pixel_size=(100.0, 100.0),
        bounds=(0.0, 0.0, 400.0, 300.0),
        bbox=(10.0, 50.0, 10.1, 50.1),
        nodata=None,
        block_bytes=12,
        values=[RasterValue(value=1, count=12)],
        values_truncated=False,
    )
    stub_service(monkeypatch, charts_tools, "describe_input", returns=description)

    result = await charts_tools.describe_file(run_context(deps), "data/x.tif")

    assert result["kind"] == "raster"
    assert result["values"] == [{"value": 1.0, "count": 12}]


def _project_file(db: Session, deps: TurnDeps, name: str) -> Path:
    """Put `name` into the project's workdir and return where to write its content."""
    return put_file(db.get_one(Project, deps.project_id), name)


async def test_describe_file_cuts_a_long_cell_and_column_name_alike(
    engine_db, deps: TurnDeps
) -> None:
    path = _project_file(engine_db, deps, "a.csv")
    path.write_text(f"{'n' * 300},b\n{'v' * 300},1\n")

    result = await charts_tools.describe_file(run_context(deps), "a.csv")

    name = "n" * 199 + "…"
    assert [c["name"] for c in result["columns"]] == [name, "b"]
    assert result["sample"] == [{name: "v" * 199 + "…", "b": 1}]
    assert "truncated" not in result


async def test_describe_file_keeps_names_apart_that_cut_to_one_text(
    engine_db, deps: TurnDeps
) -> None:
    path = _project_file(engine_db, deps, "a.nc")
    shared = "k" * 200
    long_var = "w" * 250
    data = xr.Dataset(
        {long_var: (long_var + "dim", [1.0])},
        coords={long_var + "dim": [shared + "x"]},
        attrs={shared + "a": "first", shared + "b": "second"},
    )
    data.to_netcdf(path)

    result = await charts_tools.describe_file(run_context(deps), "a.nc")

    assert result["attrs"] == {
        "k" * 199 + "\u2026": "first",
        "k" * 195 + "\u2026 (2)": "second",
    }
    (var,) = result["variables"]
    (coord,) = result["coords"]
    assert var["dims"] == [coord]
    assert len(coord) <= 200
    assert coord != var["name"]
    assert result["coords"][coord]["min"] == "k" * 199 + "\u2026"


async def test_describe_file_cuts_long_property_names(
    engine_db, deps: TurnDeps
) -> None:
    path = _project_file(engine_db, deps, "a.geojson")
    feature = {
        "type": "Feature",
        "properties": {"p" * 300: 1.5},
        "geometry": {"type": "Point", "coordinates": [0, 0]},
    }
    path.write_text(json.dumps({"type": "FeatureCollection", "features": [feature]}))

    result = await charts_tools.describe_file(run_context(deps), "a.geojson")

    assert result["properties"] == result["numeric"] == ["p" * 199 + "\u2026"]


async def test_describe_file_caps_the_columns_of_a_wide_csv(
    engine_db, deps: TurnDeps
) -> None:
    path = _project_file(engine_db, deps, "a.csv")
    names = [f"c{i}" for i in range(101)]
    path.write_text(",".join(names) + "\n" + ",".join(["1"] * 101) + "\n")

    result = await charts_tools.describe_file(run_context(deps), "a.csv")

    assert [c["name"] for c in result["columns"]] == names[:100]
    assert [list(row) for row in result["sample"]] == [names[:100]]
    assert result["truncated"] == {
        "columns": {"total": 101, "note": "Showing the first 100 of 101 columns."}
    }


async def test_describe_file_caps_netcdf_variables_coords_and_attributes(
    engine_db, deps: TurnDeps
) -> None:
    path = _project_file(engine_db, deps, "a.nc")
    many = range(101)
    xr.Dataset(
        {f"v{i}": ((), 1.0) for i in many},
        coords={f"x{i}": ((), 1.0) for i in many},
        attrs={f"a{i}": "t" for i in many},
    ).to_netcdf(path)

    result = await charts_tools.describe_file(run_context(deps), "a.nc")

    assert [v["name"] for v in result["variables"]] == [f"v{i}" for i in range(100)]
    assert len(result["coords"]) == len(result["attrs"]) == 100
    assert {k: v["total"] for k, v in result["truncated"].items()} == {
        "variables": 101,
        "coords": 101,
        "attrs": 101,
    }


async def test_describe_file_caps_the_dimensions_of_each_variable(
    engine_db, deps: TurnDeps
) -> None:
    path = _project_file(engine_db, deps, "a.nc")
    dims = [f"d{i}" for i in range(12)]
    xr.Dataset(
        {
            "wide": (dims, np.zeros([1] * 12)),
            "less": (dims[:9], np.zeros([1] * 9)),
            "flat": (dims[:8], np.zeros([1] * 8)),
        }
    ).to_netcdf(path)

    result = await charts_tools.describe_file(run_context(deps), "a.nc")

    assert [v["dims"] for v in result["variables"]] == [dims[:8]] * 3
    assert [v["shape"] for v in result["variables"]] == [[1] * 8] * 3
    assert result["truncated"] == {
        "dims": {
            "total": 12,
            "note": "Showing the first 8 of 12 dimensions of a variable.",
        }
    }


async def test_describe_file_caps_the_properties_of_a_geojson(
    engine_db, deps: TurnDeps
) -> None:
    path = _project_file(engine_db, deps, "a.geojson")
    feature = {
        "type": "Feature",
        "properties": {f"p{i}": i for i in range(101)},
        "geometry": {"type": "Point", "coordinates": [0, 0]},
    }
    path.write_text(json.dumps({"type": "FeatureCollection", "features": [feature]}))

    result = await charts_tools.describe_file(run_context(deps), "a.geojson")

    assert len(result["properties"]) == len(result["numeric"]) == 100
    assert set(result["truncated"]) == {"properties", "numeric"}


async def test_describe_file_refuses_an_unsupported_suffix(deps: TurnDeps) -> None:
    result = await charts_tools.describe_file(run_context(deps), "notes.txt")

    assert "NetCDF, GeoTIFF, GeoJSON or CSV" in result["error"]
    assert "state" not in result


def test_read_chart_touches_nothing_and_declares_no_part() -> None:
    declared = effects.of(charts_tools.toolset.tools["read_chart"].tool_def)

    assert declared.touches == ()
    assert declared.part is None


def test_read_chart_takes_one_address() -> None:
    schema = charts_tools.toolset.tools["read_chart"].tool_def.parameters_json_schema

    assert schema["required"] == ["address"]
    assert schema["properties"]["address"]["type"] == "string"


async def test_read_chart_reads_what_create_chart_drew(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(monkeypatch, charts_tools, "render_chart_written", returns=_rendered())
    drawn = await charts_tools.create_chart(run_context(deps), _raw())

    result = await charts_tools.read_chart(run_context(deps), drawn["address"])

    assert (result["address"], result["version"]) == (drawn["address"], 1)
    assert result["title"] == drawn["title"]


async def test_read_chart_refusal_is_a_tool_error(deps: TurnDeps) -> None:
    result = await charts_tools.read_chart(run_context(deps), f"chart:{uuid4()}")

    assert result == {"error": "The chart shown here was deleted."}


async def test_place_charts_on_a_file_returns_its_address(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.schemas.boards import PlacedEntry
    from pypsa_app.backend.services import boards

    placed = [
        PlacedEntry(entry_id="e0", title="T", gist=None, origin="asked", existing=False)
    ]
    stub = stub_service(monkeypatch, boards, "place_charts", returns=placed)

    result = await charts_tools.place_charts(
        run_context(deps), [{"definition": _raw()}], file="data/costs.csv"
    )

    assert stub.args[2:4] == ("figure", "data/costs.csv")
    (entry,) = result["placed"]
    assert entry["address"] == {
        "surface": "file:data/costs.csv",
        "section": "figure",
        "item": "e0",
    }


async def test_place_charts_takes_exactly_one_target(deps: TurnDeps) -> None:
    result = await charts_tools.place_charts(
        run_context(deps), [{"definition": _raw()}], inputs="r", file="a.csv"
    )

    assert "exactly one of network, compare, inputs and file" in result["error"]


def _table() -> StatisticsTable:
    return StatisticsTable(
        source="statistics",
        query={"metric": "optimal_capacity"},
        networks=[NETWORK_ID],
    )


def _table_rendered(rows: int = 25) -> TableRenderResponse:
    return TableRenderResponse(
        title="Optimal capacity",
        columns=[
            TableColumn(name="carrier", numeric=False),
            TableColumn(name="optimal_capacity", numeric=True),
        ],
        rows=[[f"c{i}", float(i)] for i in range(rows)],
        total_rows=rows,
        unit="GW",
        notes=["a note"],
        networks=[],
    )


def _tables(db) -> list[Document]:
    db.expire_all()
    return list(db.scalars(select(Document).where(Document.kind == "table")))


async def test_create_table_stores_one_unlisted_table_pinned_by_its_part(
    engine_db, deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch, charts_tools, "render_table_request", returns=_table_rendered()
    )

    result = await charts_tools.create_table(
        run_context(deps), _table(), caption="By carrier"
    )

    [document] = _tables(engine_db)
    assert document.listed is False
    [version] = engine_db.scalars(select(DocumentVersion))
    assert version.message_id == deps.message_id
    assert TableBody.model_validate(version.body) == TableBody(
        definition=_table(), caption="By carrier"
    )
    assert result == {
        "address": f"table:{document.id}@1",
        "title": "Optimal capacity",
        "definition": {
            "source": "statistics",
            "query": {"metric": "optimal_capacity"},
            "networks": [NETWORK_ID],
        },
        "project_id": str(deps.project_id),
        "columns": [
            {"name": "carrier", "numeric": False},
            {"name": "optimal_capacity", "numeric": True},
        ],
        "total_rows": 25,
        "unit": "GW",
        "notes": ["a note"],
        "sample": [[f"c{i}", float(i)] for i in range(20)],
    }
    declared = effects.of(charts_tools.toolset.tools["create_table"].tool_def)
    assert declared.touches == ("documents",)
    (ref,) = ref_parts(declared, result)
    assert ref.part == TablePart(
        type="table",
        project_id=deps.project_id,
        address=f"table:{document.id}@1",
        title="Optimal capacity",
    )


async def test_create_table_cuts_long_text_in_its_sample(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    rendered = _table_rendered(1).model_copy(update={"rows": [["x" * 5000, 1.0]]})
    stub_service(monkeypatch, charts_tools, "render_table_request", returns=rendered)

    result = await charts_tools.create_table(run_context(deps), _table())

    assert result["sample"] == [["x" * 199 + "…", 1.0]]


async def test_create_table_cuts_a_long_column_name(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    rendered = _table_rendered(1).model_copy(
        update={"columns": [TableColumn(name="n" * 5000, numeric=False)]}
    )
    stub_service(monkeypatch, charts_tools, "render_table_request", returns=rendered)

    result = await charts_tools.create_table(run_context(deps), _table())

    assert result["columns"] == [{"name": "n" * 199 + "…", "numeric": False}]


async def test_create_table_cuts_a_long_unit_and_note(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    rendered = _table_rendered(1).model_copy(
        update={"unit": "u" * 5000, "notes": ["n" * 5000]}
    )
    stub_service(monkeypatch, charts_tools, "render_table_request", returns=rendered)

    result = await charts_tools.create_table(run_context(deps), _table())

    assert result["unit"] == "u" * 199 + "…"
    assert result["notes"] == ["n" * 999 + "…"]


async def test_create_table_refusal_is_an_error_result_that_stores_nothing(
    engine_db, deps: TurnDeps
) -> None:
    query = {"variable": "cf"}
    invalid = FileTable(source="table", query=query, files=["inputs/a.csv"])

    result = await charts_tools.create_table(run_context(deps), invalid)

    assert "are for a NetCDF file" in result["error"]
    assert _tables(engine_db) == []


async def test_create_table_on_an_unservable_file_returns_state_and_hint(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    cls, detail = files.STATE_ERRORS["live"]
    error = cls(f"{detail}: inputs/a.csv")
    error.file_state = FileState("inputs/a.csv", "live", size=5)
    stub_service(monkeypatch, charts_tools, "render_table_request", raises=error)

    result = await charts_tools.create_table(run_context(deps), _table())

    assert (result["state"], result["path"]) == ("live", "inputs/a.csv")
    assert "wait for the run" in result["hint"]


@pytest.mark.parametrize("name", ["create_table", "adjust_chart"])
def test_a_caption_over_4000_characters_is_sent_back_to_the_model(name: str) -> None:
    validator = charts_tools.toolset.tools[name].function_schema.validator
    args: dict[str, Any] = {
        "definition": table_body().definition.model_dump(mode="json")
    }
    if name == "adjust_chart":
        args = {"address": "chart:x", "definition": _raw()}

    validator.validate_python({**args, "caption": "c" * 4000})
    with pytest.raises(ValidationError, match="caption"):
        validator.validate_python({**args, "caption": "c" * 4001})


@pytest.mark.parametrize("count", [20, 21])
async def test_a_place_charts_call_takes_at_most_20_items(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch, count: int
) -> None:
    from pydantic_ai import Agent
    from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
    from pydantic_ai.models.function import FunctionModel

    from pypsa_app.backend.services import boards

    stub = stub_service(monkeypatch, boards, "place_charts", returns=[])
    args = {"items": [{"entry": "e"}] * count, "network": "n"}

    def call_once(messages: list, _: object) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(parts=[ToolCallPart("place_charts", args)])
        return ModelResponse(parts=[TextPart("done")])

    agent = Agent(
        FunctionModel(call_once), deps_type=TurnDeps, toolsets=[charts_tools.toolset]
    )
    result = await agent.run("place", deps=deps)

    refused = "at most 20 items" in str(result.all_messages()[2].parts)
    assert (refused, bool(stub.calls)) == (count > 20, count <= 20)
