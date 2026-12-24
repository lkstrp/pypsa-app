"""Chart tools: create_chart over the app's chart services, the short family
prose and the reference a kind's fields come from.
"""

import dataclasses
import json
import string
import uuid
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError
from pydantic_ai import ModelRetry

from pypsa_app.backend.agent import charts_tools, effects
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.events import ref_parts
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.agent import ChartPart
from pypsa_app.backend.schemas.boards import PlaceDefinition, PlaceEntry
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
from pypsa_app.backend.schemas.directive import chart_directive, definition_payload
from pypsa_app.backend.schemas.turn import ProjectDirInfo
from pypsa_app.backend.services.charts.definition import parse_definition, source_of
from pypsa_app.backend.services.charts.encoding import MAX_SERIES
from pypsa_app.backend.services.charts.limits import MAX_PANELS
from pypsa_app.backend.services.charts.recipes import NetworkSet, recipes
from pypsa_app.backend.services.projects import files
from pypsa_app.backend.services.projects.file_state import FileState
from recordstats import METRICS, StatisticsParams
from tests.support.agent import (
    bare_deps,
    deps_for,
    run_context,
)
from tests.support.agent_services import stub_service

RAW_GUIDE = TREE.family("charts")
CHART_GUIDE = charts_tools.instructions(run_context(bare_deps())) or ""
NETWORK_ID = "22222222-3333-4444-5555-666666666666"
DIRECTIVE = (
    f'::chart{{source="statistics" form="bar" networks=\'["{NETWORK_ID}"]\' '
    'query=\'{"metric":"optimal_capacity"}\'}'
)

NETWORK_RECIPES = recipes("network")


@pytest.fixture
def deps(engine_db) -> TurnDeps:
    deps = deps_for(engine_db)
    deps.project = ProjectDirInfo(
        project_id=str(deps.project_id),
        workflow_url="http://repo",
        workdir=f"/nonexistent/projects/{deps.project_id}",
    )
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
        directive=DIRECTIVE,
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
        "chart_id",
        "definition",
        "directive",
        "title",
        "lint",
        "project_id",
    }
    assert result["directive"] == DIRECTIVE
    assert result["definition"] == definition_payload(_rendered().definition)
    assert result["definition"]["query"] == {"metric": "optimal_capacity"}
    assert result["title"] == "Capacity"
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


async def test_create_chart_passes_the_facet(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    render = stub_service(
        monkeypatch, charts_tools, "render_chart_written", returns=_rendered()
    )

    await charts_tools.create_chart(run_context(deps), _raw(facet="network"))

    assert render.args[2].facet == "network"


async def test_create_chart_refuses_an_unknown_source_and_names_the_kinds(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    render = stub_service(
        monkeypatch, charts_tools, "render_chart_written", returns=_rendered()
    )

    with pytest.raises(ModelRetry) as refused:
        await charts_tools.create_chart(run_context(deps), _raw(source="pie"))

    assert not render.called
    assert "source must be one of statistics, compare" in refused.value.message
    assert "'pie'" in refused.value.message


async def test_create_chart_refusal_names_the_field_and_points_at_the_reference(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    render = stub_service(
        monkeypatch, charts_tools, "render_chart_written", returns=_rendered()
    )

    with pytest.raises(ModelRetry) as refused:
        await charts_tools.create_chart(
            run_context(deps), _raw(query={"metric": "nope"}, stacked=True)
        )

    assert not render.called
    lines = refused.value.message.splitlines()
    assert lines[0].startswith("query.metric: Input should be")
    assert "stacked: Extra inputs are not permitted" in lines
    assert lines[-1].startswith('`chart_reference` with "statistics" lists')


async def test_a_rule_of_the_kind_is_refused_with_its_own_words(
    deps: TurnDeps,
) -> None:
    with pytest.raises(ModelRetry) as refused:
        await charts_tools.create_chart(
            run_context(deps),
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


def test_a_facet_on_a_heatmap_is_refused_before_the_tool_runs() -> None:
    with pytest.raises(ValidationError, match="form 'heatmap' draws no facets"):
        StatisticsChart(
            source="statistics",
            form="heatmap",
            query=StatisticsParams(metric="prices"),
            networks=[NETWORK_ID],
            facet="carrier",
        )


async def test_a_disabled_user_cannot_render(
    engine_db, deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.models import User, UserStatus

    render = stub_service(
        monkeypatch, charts_tools, "render_chart_written", returns=_rendered()
    )
    user = engine_db.get(User, deps.user_id)
    user.status = UserStatus.DISABLED
    engine_db.commit()

    result = await charts_tools.create_chart(run_context(deps), _raw())

    assert result == {"error": "Your account is disabled"}
    assert not render.called


async def test_create_chart_result_fires_a_chart_event(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(monkeypatch, charts_tools, "render_chart_written", returns=_rendered())
    result = await charts_tools.create_chart(run_context(deps), _raw())

    chart = effects.of(charts_tools.toolset.tools["create_chart"].tool_def)
    (ref,) = ref_parts(chart, result)
    assert isinstance(ref.part, ChartPart)
    assert "directive" not in ref.part.model_dump()
    assert ref.part.title == result["title"]
    assert str(ref.part.project_id) == result["project_id"]
    assert isinstance(ref.part.definition, StatisticsChart)
    assert ref.part.definition.source == "statistics"
    assert "lint" not in ref.part.model_dump()
    assert "lint" in result
    assert ref.part.chart_id == result["chart_id"]
    assert ref_parts(chart, {"error": "x"}) == []


async def test_create_chart_uses_the_tool_call_id_as_chart_id(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(monkeypatch, charts_tools, "render_chart_written", returns=_rendered())
    ctx = dataclasses.replace(run_context(deps), tool_call_id="call_abc")

    result = await charts_tools.create_chart(ctx, _raw())

    assert result["chart_id"] == "call_abc"


async def test_create_chart_mints_a_chart_id_without_a_tool_call_id(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(monkeypatch, charts_tools, "render_chart_written", returns=_rendered())
    ctx = run_context(deps)
    assert ctx.tool_call_id is None

    first = await charts_tools.create_chart(ctx, _raw())
    second = await charts_tools.create_chart(ctx, _raw())

    assert len(first["chart_id"]) == 32
    assert first["chart_id"] != second["chart_id"]


def test_a_stored_chart_part_without_chart_id_still_validates() -> None:
    part = ChartPart.model_validate(
        {
            "type": "chart",
            "project_id": str(uuid4()),
            "definition": _definition().model_dump(mode="json"),
            "title": "Capacity",
        }
    )

    assert part.chart_id is None


def test_the_chart_tools_take_a_definition_as_a_plain_object() -> None:
    schema = charts_tools.toolset.tools["create_chart"].tool_def.parameters_json_schema

    assert set(schema["required"]) == {"definition"}
    assert schema["properties"]["definition"]["type"] == "object"
    assert "$defs" not in schema
    items = charts_tools.toolset.tools["place_charts"].tool_def.parameters_json_schema
    assert items["properties"]["items"]["items"]["type"] == "object"
    assert "$defs" not in items


def test_the_chart_tools_stay_small_in_the_prompt() -> None:
    """The definition schema is in no tool: a kind's fields come on request."""
    sent = sum(
        len(tool.tool_def.description or "")
        + len(json.dumps(tool.tool_def.parameters_json_schema))
        for tool in charts_tools.toolset.tools.values()
    )

    assert sent < 8_000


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


async def test_chart_reference_returns_each_kinds_forms_and_query_fields(
    deps: TurnDeps,
) -> None:
    for variant in CHART_VARIANTS:
        source = source_of(variant)
        text = await charts_tools.chart_reference(run_context(deps), source)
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


async def test_chart_reference_refuses_an_unknown_kind_with_the_kinds(
    deps: TurnDeps,
) -> None:
    result = await charts_tools.chart_reference(run_context(deps), "pie")

    assert isinstance(result, dict)
    assert "no chart kind 'pie'" in result["error"]
    for variant in CHART_VARIANTS:
        assert source_of(variant) in result["error"]
    assert "style, echarts" in result["error"]


def test_the_toolset_raises_its_retry_cap_for_schema_refusals() -> None:
    assert charts_tools.toolset.max_retries == 3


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


def test_chart_guide_states_definitions_and_the_directive_contract() -> None:
    text = " ".join(CHART_GUIDE.split())
    assert "A chart is a definition, never a script or an option" in text
    assert "directive is the full definition" in text
    assert "repairing a broken network path" in text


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
    assert "read_chart" in CHART_GUIDE
    assert "keeping its style and echarts" in CHART_GUIDE
    for message in (
        'Adjust the chat chart "<title>" (chart <chartId>): <text>',
        (
            'Adjust the figure "<title>" on <boardName> '
            "(board <kind> <scopeId>, entry <entryId>): <text>"
        ),
        (
            'Adjust the chart "<title>" in report <reportName> '
            "(report <slug>, chart <n>): <text>"
        ),
    ):
        assert message in " ".join(CHART_GUIDE.split()), message


async def test_place_charts_refusal_names_the_item_and_places_nothing(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.services import boards

    stub = stub_service(monkeypatch, boards, "place_charts", returns=[])
    cases = [
        ([{"definition": _raw()}, {"caption": "x"}], "item 1: give a `definition`"),
        ([{"definition": _raw(source="pie")}], "item 0: definition.source must be"),
        ([{"definition": _raw(form="pie")}], "item 0: definition.form: Input should"),
        ([{"definition": _raw(), "note": "x"}], "item 0: note: Extra inputs"),
        ([{"entry": ""}], "item 0: entry: String should have at least 1"),
    ]
    for items, expected in cases:
        with pytest.raises(ModelRetry) as refused:
            await charts_tools.place_charts(run_context(deps), items, network="n")
        assert expected in refused.value.message, refused.value.message
    assert stub.calls == []


async def test_a_model_stuck_on_a_definition_runs_into_the_retry_cap(
    deps: TurnDeps,
) -> None:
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
        await agent.run("draw", deps=deps)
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


async def test_place_charts_notes_the_documents_it_wrote(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.schemas.boards import PlacedEntry
    from pypsa_app.backend.services import boards

    made, edited, shown = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    placed = [
        PlacedEntry(
            entry_id=name,
            title=name,
            gist=None,
            origin="asked",
            existing=existing,
            document_id=document_id,
            document=document,
        )
        for name, existing, document_id, document in (
            ("a", False, made, "created"),
            ("b", False, edited, "edited"),
            ("c", True, shown, None),
        )
    ]
    stub_service(monkeypatch, boards, "place_charts", returns=placed)

    result = await charts_tools.place_charts(
        run_context(deps), [{"entry": "a"}], network="results/base.record"
    )

    assert deps.turn_changes.documents == {made: "created", edited: "edited"}
    declared = effects.of(charts_tools.toolset.tools["place_charts"].tool_def)
    parts = ref_parts(declared, result)
    assert [p.part.document_id for p in parts] == [made, edited, shown]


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


async def test_place_charts_refuses_the_removed_run_argument(
    deps: TurnDeps,
) -> None:
    with pytest.raises(TypeError, match="run"):
        await charts_tools.place_charts(
            run_context(deps),
            [{"definition": _raw()}],
            run="11111111-2222-3333-4444-555555555555",  # type: ignore[call-arg]
        )


async def test_a_chart_ref_part_carries_the_results_scope(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.schemas.boards import PlacedEntry
    from pypsa_app.backend.services import boards

    placed = [
        PlacedEntry(entry_id="e0", title="T", gist=None, origin="asked", existing=False)
    ]
    stub_service(monkeypatch, boards, "place_charts", returns=placed)

    result = await charts_tools.place_charts(
        run_context(deps), [{"definition": _raw()}], network="results/base.record"
    )

    declared = effects.of(charts_tools.toolset.tools["place_charts"].tool_def)
    (part,) = ref_parts(declared, result)
    assert str(part.part.address) == "network:results/base.record#results/e0"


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

    assert "error" in result
    assert stub.calls == []


def test_place_charts_no_longer_accepts_a_map_target() -> None:
    schema = charts_tools.toolset.tools["place_charts"].tool_def.parameters_json_schema

    assert "map" not in schema["properties"]
    assert set(schema["properties"]) == {"items", "network", "compare", "inputs"}


_FILE_DEFINITION = {"source": "grid", "query": {}, "files": ["cutouts/wind.nc"]}


async def test_create_chart_with_a_file_bound_definition_returns_the_directive(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    definition = parse_definition(_FILE_DEFINITION)
    rendered = _rendered().model_copy(
        update={"definition": definition, "directive": chart_directive(definition)}
    )
    stub_service(monkeypatch, charts_tools, "render_chart_written", returns=rendered)

    result = await charts_tools.create_chart(run_context(deps), _FILE_DEFINITION)

    assert result["directive"].startswith('::chart{source="grid"')
    assert "cutouts/wind.nc" in result["directive"]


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
        values=[RasterValue(value=1, count=12)],
        values_truncated=False,
    )
    stub_service(monkeypatch, charts_tools, "describe_input", returns=description)

    result = await charts_tools.describe_file(run_context(deps), "data/x.tif")

    assert result["kind"] == "raster"
    assert result["values"] == [{"value": 1.0, "count": 12}]


async def test_describe_file_refuses_an_unsupported_suffix(deps: TurnDeps) -> None:
    result = await charts_tools.describe_file(run_context(deps), "notes.txt")

    assert "NetCDF, GeoTIFF, GeoJSON or CSV" in result["error"]
    assert "state" not in result


def test_read_chart_touches_nothing_and_declares_no_part() -> None:
    declared = effects.of(charts_tools.toolset.tools["read_chart"].tool_def)

    assert declared.touches == ()
    assert declared.part is None


def test_read_chart_schema_is_a_union_discriminated_on_surface() -> None:
    schema = charts_tools.toolset.tools["read_chart"].tool_def.parameters_json_schema

    ref = schema["properties"]["ref"]
    assert ref["discriminator"]["propertyName"] == "surface"
    assert len(ref["oneOf"]) == 3


async def test_read_chart_returns_the_service_result(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.schemas.agent import ChatChartRef
    from pypsa_app.backend.services.assistant import chart_readback

    answer = {"surface": "chat", "chart": "c1", "definition": {}}
    stub = stub_service(
        monkeypatch, chart_readback, "read_chart_action", returns=answer
    )
    ref = ChatChartRef(surface="chat", chart="c1")

    result = await charts_tools.read_chart(run_context(deps), ref)

    assert result == answer
    assert stub.args[2:] == (deps.session_id, deps.focused_report_id, ref)


async def test_read_chart_refusal_is_a_tool_error(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pypsa_app.backend.errors import NotFoundError
    from pypsa_app.backend.schemas.agent import ChatChartRef
    from pypsa_app.backend.services.assistant import chart_readback

    stub_service(
        monkeypatch,
        chart_readback,
        "read_chart_action",
        raises=NotFoundError("Chart 'x' is not in this chat."),
    )

    result = await charts_tools.read_chart(
        run_context(deps), ChatChartRef(surface="chat", chart="x")
    )

    assert result == {"error": "Chart 'x' is not in this chat."}
