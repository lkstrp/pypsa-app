"""Knowledge retrieval tools and the honesty gates they enforce.

The tools read the turn's bound `Knowledge` handle over the fixture tree. What
is worth pinning is the shape the model sees: the honest parts of a topic first,
one model section instead of a whole card, retries that name the next call
instead of a path, and a toolset gated on the turn's handle.
"""

import shutil
from pathlib import Path

import pytest
from pydantic import TypeAdapter
from pydantic_ai import ModelRetry

from knowledge import Registry
from pypsa_app.backend.agent import knowledge_tools
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.schemas.models import ModelSummary
from pypsa_app.backend.schemas.questions import QuestionDraft
from pypsa_app.backend.schemas.turn import ProjectDirInfo
from pypsa_app.backend.services.charts.presets import PRESETS
from pypsa_app.backend.services.study.asks import _check_draft
from tests.support.agent import (
    bare_deps,
    instructions_text,
    run_context,
    tool_names,
)
from tests.support.knowledge import (
    FIXTURE_TREE,
    METHOD_SCRIPT,
    add_method_script,
    fixture_knowledge,
    fixture_policy,
)
from tests.support.settings import settings_override

KNOWLEDGE_TOOLS = {
    "list_topics",
    "get_topic_card",
    "get_topic_approach",
    "find_runs",
    "list_carriers",
    "get_carrier",
    "get_method",
    "get_quantity",
    "get_data_quality",
    "get_input_figures",
    "list_models",
}


@pytest.fixture
def deps() -> TurnDeps:
    return bare_deps(knowledge=fixture_knowledge(), policy=fixture_policy())


def composed(rel: str, model: str = "alpha", root: Path = FIXTURE_TREE) -> str:
    """A card as the tools return it: the general file, then the model's."""
    general = (root / "general" / rel).read_text()
    own = (root / "models" / model / rel).read_text()
    return general + ("\n" if general.endswith("\n") else "\n\n") + own


def bind(deps: TurnDeps, tmp_path: Path, model: str) -> TurnDeps:
    """`deps` bound to `model` of the fixture registry plus a second model `beta`
    that covers the topics `alpha` and `beta` and the wind carrier only."""
    root = tmp_path / "registry"
    if not root.exists():
        _build_beta(root)
    deps.knowledge = Registry.open(root).knowledge(model)
    return deps


def _build_beta(root: Path) -> None:
    shutil.copytree(FIXTURE_TREE, root)
    source, target = root / "models" / "alpha", root / "models" / "beta"
    target.mkdir()
    (target / "model.yaml").write_text(
        (source / "model.yaml").read_text().replace("id: alpha", "id: beta")
    )
    (target / "topics").mkdir()
    for slug in ("alpha", "beta"):
        shutil.copy(source / "topics" / "alpha.md", target / "topics" / f"{slug}.md")
    wind = Path("carriers") / "generation_conversion" / "wind.md"
    (target / wind).parent.mkdir(parents=True)
    shutil.copy(source / wind, target / wind)


# --- visibility gate --------------------------------------------------------


async def test_knowledge_tools_exposed_with_a_knowledge_handle(
    deps: TurnDeps,
) -> None:
    assert KNOWLEDGE_TOOLS <= await tool_names(deps)


async def test_knowledge_tools_hidden_without_a_knowledge_handle(
    deps: TurnDeps,
) -> None:
    deps.knowledge = None

    names = await tool_names(deps)

    assert names & KNOWLEDGE_TOOLS == set()
    assert {"read_report", "save_report"} <= names


@pytest.mark.parametrize("name", sorted(KNOWLEDGE_TOOLS))
def test_no_knowledge_tool_has_a_model_parameter(name: str) -> None:
    schema = knowledge_tools.toolset.tools[name].function_schema.json_schema
    assert "model" not in schema.get("properties", {})


# --- topics -----------------------------------------------------------------


async def test_the_general_only_turn_still_offers_the_tools_and_the_index(
    deps: TurnDeps,
) -> None:
    deps.knowledge = fixture_knowledge(None)

    names = await tool_names(deps)
    text = await instructions_text(deps)

    assert "list_models" in names
    assert "Card index, general tree only" in text
    assert "[no " not in text


async def test_list_topics_returns_summary_rows(deps: TurnDeps) -> None:
    rows = await knowledge_tools.list_topics(run_context(deps))

    assert [row["id"] for row in rows] == ["alpha", "beta"]
    assert rows[0]["title"] == "Onshore wind expansion"
    assert rows[0]["question"].startswith("How much onshore wind")
    assert set(rows[0]) == {"id", "title", "question", "covered"}


async def test_list_topics_flags_the_topics_the_model_has_no_section_for(
    deps: TurnDeps, tmp_path: Path
) -> None:
    both = await knowledge_tools.list_topics(run_context(bind(deps, tmp_path, "beta")))
    own = await knowledge_tools.list_topics(run_context(bind(deps, tmp_path, "alpha")))

    assert [(row["id"], row["covered"]) for row in both] == [
        ("alpha", True),
        ("beta", True),
    ]
    assert [(row["id"], row["covered"]) for row in own] == [
        ("alpha", True),
        ("beta", False),
    ]


async def test_list_topics_without_a_model_lists_the_general_tree(
    deps: TurnDeps,
) -> None:
    deps.knowledge = fixture_knowledge(None)

    rows = await knowledge_tools.list_topics(run_context(deps))

    assert [(row["id"], row["covered"]) for row in rows] == [
        ("alpha", False),
        ("beta", False),
    ]


GENERAL_ALPHA = FIXTURE_TREE / "general" / "topics" / "alpha.md"
MODEL_ALPHA = FIXTURE_TREE / "models" / "alpha" / "topics" / "alpha.md"


async def test_topic_card_is_the_general_card_and_what_an_answer_consists_of(
    deps: TurnDeps,
) -> None:
    card = await knowledge_tools.get_topic_card(run_context(deps), "alpha")

    assert list(card) == ["card", "deliverables", "asks", "covered"]
    # the card as written, minus the blocks that come as data beside it
    general = GENERAL_ALPHA.read_text()
    head, body = general.split("deliverables:\n", 1)
    assert card["card"] == head + body[body.index("---\n") :]
    assert "quantities:\n- id: system-cost" in card["card"]
    assert "## Concept" in card["card"]
    assert "## Limitations" not in card["card"]
    assert card["covered"] is True
    assert card["asks"] == []


async def test_topic_card_draws_a_preset_deliverable_from_the_preset(
    deps: TurnDeps,
) -> None:
    card = await knowledge_tools.get_topic_card(run_context(deps), "alpha")

    preset = PRESETS["capacity_mix"]
    # `not_a_preset` names no preset the app has, so it is left out
    assert card["deliverables"] == [
        {
            "id": "capacity_mix",
            "kind": "figure",
            "title": "Capacity by carrier",
            "shows": "the onshore wind build next to the other carriers",
            "preset": "capacity_mix",
            "purpose": preset.purpose,
            "source": preset.source,
            "form": preset.form,
            "query": dict(preset.query),
        }
    ]


ANSWER = """user_inputs:
- kind: number
  key: site_heat
  question: How much heat does the site need?
  hint: Steam, all hours.
  default: 40
  unit: MW
  source: a typical mill
- kind: number
  key: hp_cop
  question: Which efficiency?
  default: 2.3
  presets: [{value: 1.8}, {value: 2.3}, {value: 3.0, tag: best}]
- kind: number
  key: loan
  question: Which loan?
  fields:
  - {name: share, label: Share, default: 0.6}
- kind: choice
  key: support
  question: Which support applies?
  options:
  - {value: none, label: None}
  - {value: grant, label: Grant, default: true}
- kind: text
  key: site_location
  question: Where is the site?
  readings: [a town, a postcode]
deliverables:
- id: verdict
  kind: table
  title: Verdict
  shows: whether it pays
  file: analysis/results/verdict.csv
  columns: [metric, value]
- id: cash
  kind: figure
  title: Cash flow
  shows: the running total
  file: analysis/results/cash_flow.csv
  chart:
    form: line
    query: {x: year, value: total}
    facet: case
"""


def with_answer(deps: TurnDeps, tmp_path: Path) -> TurnDeps:
    root = tmp_path / "registry"
    shutil.copytree(FIXTURE_TREE, root)
    path = root / "general" / "topics" / "beta.md"
    path.write_text(path.read_text().replace("when_to_use:", f"{ANSWER}when_to_use:"))
    deps.knowledge = Registry.open(root).knowledge("alpha")
    return deps


async def test_topic_card_text_leaves_out_what_comes_as_data(
    deps: TurnDeps, tmp_path: Path
) -> None:
    card = await knowledge_tools.get_topic_card(
        run_context(with_answer(deps, tmp_path)), "beta"
    )

    assert card["card"] == (FIXTURE_TREE / "general" / "topics" / "beta.md").read_text()
    assert len(card["asks"]) == 5
    assert len(card["deliverables"]) == 2


async def test_topic_card_turns_user_inputs_into_question_drafts(
    deps: TurnDeps, tmp_path: Path
) -> None:
    card = await knowledge_tools.get_topic_card(
        run_context(with_answer(deps, tmp_path)), "beta"
    )

    assert card["asks"] == [
        {
            "kind": "number",
            "key": "site_heat",
            "question": "How much heat does the site need?",
            "hint": "Steam, all hours. Source: a typical mill.",
            "presets": [{"value": 40.0, "tag": "typical", "default": True}],
            "fields": [],
            "unit": "MW",
        },
        {
            "kind": "number",
            "key": "hp_cop",
            "question": "Which efficiency?",
            "presets": [
                {"value": 1.8, "default": False},
                {"value": 2.3, "tag": "typical", "default": True},
                {"value": 3.0, "tag": "best", "default": False},
            ],
            "fields": [],
        },
        {
            "kind": "number",
            "key": "loan",
            "question": "Which loan?",
            "presets": [],
            "fields": [{"name": "share", "label": "Share", "default": 0.6}],
        },
        {
            "kind": "choice",
            "key": "support",
            "question": "Which support applies?",
            "options": [
                {"value": "none", "label": "None", "default": False},
                {"value": "grant", "label": "Grant", "default": True},
            ],
            "multiple": False,
        },
        {
            "kind": "text",
            "key": "site_location",
            "question": "Where is the site?",
            "readings": ["a town", "a postcode"],
        },
    ]
    adapter: TypeAdapter[QuestionDraft] = TypeAdapter(QuestionDraft)
    for ask in card["asks"]:
        _check_draft(adapter.validate_python(ask))


async def test_topic_card_gives_a_file_deliverable_as_a_chart_definition_or_a_table(
    deps: TurnDeps, tmp_path: Path
) -> None:
    card = await knowledge_tools.get_topic_card(
        run_context(with_answer(deps, tmp_path)), "beta"
    )

    assert card["deliverables"] == [
        {
            "id": "verdict",
            "kind": "table",
            "title": "Verdict",
            "shows": "whether it pays",
            "file": "analysis/results/verdict.csv",
            "columns": ["metric", "value"],
        },
        {
            "id": "cash",
            "kind": "figure",
            "title": "Cash flow",
            "shows": "the running total",
            "definition": {
                "source": "table",
                "form": "line",
                "files": ["analysis/results/cash_flow.csv"],
                "query": {"x": "year", "value": "total"},
                "facet": "case",
            },
        },
    ]


async def test_topic_card_unknown_slug_is_retryable(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="No topic 'gamma'"):
        await knowledge_tools.get_topic_card(run_context(deps), "gamma")


async def test_an_uncovered_topic_is_flagged_with_a_note(deps: TurnDeps) -> None:
    card = await knowledge_tools.get_topic_card(run_context(deps), "beta")

    assert card == {
        "card": (FIXTURE_TREE / "general" / "topics" / "beta.md").read_text(),
        "deliverables": [],
        "asks": [],
        "covered": False,
        "note": (
            "alpha has no approach for this topic; do not carry another model's over."
        ),
    }


async def test_a_card_read_without_a_model_says_no_model_is_bound(
    deps: TurnDeps,
) -> None:
    deps.knowledge = fixture_knowledge(None)

    card = await knowledge_tools.get_topic_card(run_context(deps), "alpha")

    assert card["covered"] is False
    assert card["note"].startswith("No model is bound")


async def test_topic_approach_is_the_models_side_of_the_topic(deps: TurnDeps) -> None:
    found = await knowledge_tools.get_topic_approach(run_context(deps), "alpha")

    assert found == {"card": MODEL_ALPHA.read_text()}
    assert "## Limitations" in found["card"]


async def test_topic_approach_of_an_uncovered_topic_is_a_note(deps: TurnDeps) -> None:
    found = await knowledge_tools.get_topic_approach(run_context(deps), "beta")

    assert found["card"] is None
    assert found["note"].startswith("alpha has no approach for this topic")


# --- runs -------------------------------------------------------------------


async def test_find_runs_lists_each_config_with_its_runs(deps: TurnDeps) -> None:
    rows = await knowledge_tools.find_runs(run_context(deps))

    assert [row["id"] for row in rows] == ["alpha-base", "alpha-variant"]
    base, variant = rows
    assert base["status"] == "solved"
    assert base["missing"] == []
    assert base["estimate"] == {"cpu_hours": 10.0, "wall_hours": 2.0}
    assert base["runs"] == [
        {
            "name": "alpha-base",
            "ref": "ee7c6d86",
            "weather_year": 2013,
            "status": "solved",
            "horizons": [2030],
            "files": ["results/alpha-base/networks/solved_2030.nc"],
            "files_in": None,
            "known_issues": ["One horizon only."],
            "stale_ref": False,
        }
    ]
    # a variation shows the fields it leaves out as its root has them
    assert variant["status"] == "proposed"
    assert variant["based_on"] == "alpha-base"
    assert variant["regions"] == 5
    assert variant["countries"] == 2
    assert variant["provides"] == ["system-cost"]
    assert variant["estimate"] == {"cpu_hours": 8.0, "wall_hours": 2.0}
    assert variant["changes"][0]["key"] == "run.name"


async def test_find_runs_ranks_by_the_quantities_a_topic_needs(
    deps: TurnDeps, tmp_path: Path
) -> None:
    root = tmp_path / "registry"
    shutil.copytree(FIXTURE_TREE, root)
    topic = root / "general" / "topics" / "alpha.md"
    topic.write_text(
        topic.read_text().replace(
            "- id: system-cost\n", "- id: system-cost\n- id: wind-share\n"
        )
    )
    variant = root / "models" / "alpha" / "configs" / "alpha-variant.yaml"
    variant.write_text(variant.read_text() + "provides: [system-cost, wind-share]\n")
    deps.knowledge = Registry.open(root).knowledge("alpha")

    rows = await knowledge_tools.find_runs(run_context(deps), "alpha")

    assert [(row["id"], row["missing"]) for row in rows] == [
        ("alpha-variant", []),
        ("alpha-base", ["wind-share"]),
    ]


async def test_find_runs_sees_the_files_a_project_holds_and_a_stale_ref(
    deps: TurnDeps, tmp_path: Path
) -> None:
    root = tmp_path / "registry"
    shutil.copytree(FIXTURE_TREE, root)
    run = root / "models" / "alpha" / "runs" / "alpha-base.yaml"
    run.write_text(
        run.read_text().replace(
            "workflow_ref: ee7c6d86e475ee17a6af6d49ebf5ba8118b16723",
            "workflow_ref: 0123456789abcdef0123456789abcdef01234567",
        )
    )
    deps.knowledge = Registry.open(root).knowledge("alpha")
    workdir = tmp_path / "project"
    solved = workdir / "results" / "alpha-base" / "networks" / "solved_2030.nc"
    solved.parent.mkdir(parents=True)
    solved.write_bytes(b"abc")
    deps.project = ProjectDirInfo(
        project_id=deps.project.project_id, workdir=str(workdir)
    )

    rows = await knowledge_tools.find_runs(run_context(deps))

    assert rows[0]["runs"][0]["files_in"] == "project"
    assert rows[0]["runs"][0]["stale_ref"] is True

    solved.write_bytes(b"ab")
    rows = await knowledge_tools.find_runs(run_context(deps))

    assert rows[0]["runs"][0]["files_in"] is None


def _registered(data_dir: Path, content: bytes) -> Path:
    """The fixture run's one solved file in the instance's folder of registered runs."""
    settings_override(mode="local", app={"data_dir": str(data_dir)})
    root = data_dir / "registered-runs" / "alpha"
    solved = root / "results" / "alpha-base" / "networks" / "solved_2030.nc"
    solved.parent.mkdir(parents=True)
    solved.write_bytes(content)
    return root


async def test_find_runs_points_at_the_shared_folder_when_the_project_has_no_files(
    deps: TurnDeps, tmp_path: Path
) -> None:
    _registered(tmp_path / "data", b"abc")

    rows = await knowledge_tools.find_runs(run_context(deps))

    assert rows[0]["runs"][0]["files_in"] == "instance"


async def test_find_runs_prefers_the_files_the_project_holds(
    deps: TurnDeps, tmp_path: Path
) -> None:
    _registered(tmp_path / "data", b"abc")
    workdir = tmp_path / "project"
    solved = workdir / "results" / "alpha-base" / "networks" / "solved_2030.nc"
    solved.parent.mkdir(parents=True)
    solved.write_bytes(b"abc")
    deps.project = ProjectDirInfo(
        project_id=deps.project.project_id, workdir=str(workdir)
    )

    rows = await knowledge_tools.find_runs(run_context(deps))

    assert rows[0]["runs"][0]["files_in"] == "project"


async def test_find_runs_passes_over_a_shared_file_of_another_size(
    deps: TurnDeps, tmp_path: Path
) -> None:
    _registered(tmp_path / "data", b"ab")

    rows = await knowledge_tools.find_runs(run_context(deps))

    assert rows[0]["runs"][0]["files_in"] is None


async def test_find_runs_leaves_the_shared_folder_to_local_mode(
    deps: TurnDeps, tmp_path: Path
) -> None:
    # A server-mode sandbox does not see the instance's data dir.
    _registered(tmp_path / "data", b"abc")
    settings_override(mode="server", app={"data_dir": str(tmp_path / "data")})

    rows = await knowledge_tools.find_runs(run_context(deps))

    assert rows[0]["runs"][0]["files_in"] is None


# --- carriers ---------------------------------------------------------------


async def test_list_carriers_groups_rows_by_book(deps: TurnDeps) -> None:
    rows = await knowledge_tools.list_carriers(run_context(deps))

    assert rows == {
        "generation_conversion": [
            {
                "id": "hydro",
                "title": "Hydro reservoirs and pumped storage",
                "covered": True,
            },
            {
                "id": "wind",
                "title": "Onshore and offshore wind generators",
                "covered": True,
            },
        ],
        "demand": [
            {"id": "electricity-load", "title": "Electricity load", "covered": True}
        ],
    }


async def test_list_carriers_flags_the_carriers_the_model_lacks(
    deps: TurnDeps, tmp_path: Path
) -> None:
    rows = await knowledge_tools.list_carriers(
        run_context(bind(deps, tmp_path, "beta"))
    )

    assert [(r["id"], r["covered"]) for r in rows["generation_conversion"]] == [
        ("hydro", False),
        ("wind", True),
    ]
    assert [(r["id"], r["covered"]) for r in rows["demand"]] == [
        ("electricity-load", False)
    ]


async def test_carrier_returns_the_file_text(deps: TurnDeps) -> None:
    carrier = await knowledge_tools.get_carrier(run_context(deps), "wind")

    assert carrier == {"card": composed("carriers/generation_conversion/wind.md")}


async def test_carrier_without_a_section_returns_the_concept_and_a_note(
    deps: TurnDeps, tmp_path: Path
) -> None:
    card = await knowledge_tools.get_carrier(
        run_context(bind(deps, tmp_path, "beta")), "hydro"
    )

    general = (
        FIXTURE_TREE / "general" / "carriers" / "generation_conversion" / "hydro.md"
    )
    assert card["card"] == general.read_text()
    assert card["note"].startswith("beta has no section for this card")


async def test_carrier_unknown_slug_is_retryable(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="call list_carriers"):
        await knowledge_tools.get_carrier(run_context(deps), "solar")


async def test_carrier_in_the_wrong_book_is_a_miss(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="call list_carriers"):
        await knowledge_tools.get_carrier(run_context(deps), "wind", "demand")


# --- methods ----------------------------------------------------------------


async def test_method_returns_the_file_text(deps: TurnDeps) -> None:
    method = await knowledge_tools.get_method(run_context(deps), "flat")

    assert method == {"card": composed("methods/flat.md")}


async def test_method_with_a_program_says_what_it_reads_and_writes(
    deps: TurnDeps, tmp_path: Path
) -> None:
    root = tmp_path / "registry"
    shutil.copytree(FIXTURE_TREE, root)
    add_method_script(root)
    deps.knowledge = Registry.open(root).knowledge("alpha")

    method = await knowledge_tools.get_method(run_context(deps), "flat")

    assert method["card"] == composed("methods/flat.md", root=root)
    assert method["script"] == {
        "path": "analysis/flat_program.py",
        "inputs": {
            "site_heat": "site.heat_mw: the heat the site needs, MW.",
            "hp_cop": "tech.hp_cop: heat out per electricity in.",
            "loan": "fin.loan_share: the share of the cost a loan pays.",
            "support": "support.kind: the support scheme that applies.",
        },
        "quantities": ["system-cost"],
        "outputs": {
            "verdict.csv": ["metric", "value"],
            "cash_flow.csv": ["case", "year", "total"],
        },
    }
    assert METHOD_SCRIPT not in str(method)


async def test_method_reads_a_flattened_spec(deps: TurnDeps) -> None:
    method = await knowledge_tools.get_method(run_context(deps), "dir")

    assert method["card"].startswith("---\nid: dir\n")


async def test_unknown_method_points_at_the_topic_card(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="get_topic_approach"):
        await knowledge_tools.get_method(run_context(deps), "old")


async def test_method_without_a_section_for_the_model_returns_a_note(
    deps: TurnDeps, tmp_path: Path
) -> None:
    card = await knowledge_tools.get_method(
        run_context(bind(deps, tmp_path, "beta")), "dir"
    )

    assert card["note"].startswith("beta has no section for this card")
    assert card["card"] == (FIXTURE_TREE / "general" / "methods" / "dir.md").read_text()


# --- data quality -----------------------------------------------------------


async def test_data_quality_accepts_a_lower_case_code(deps: TurnDeps) -> None:
    card = await knowledge_tools.get_data_quality(run_context(deps), "de")

    assert card == {
        "country": "DE",
        "name": "Germany",
        "families": {"demand-balances": "B"},
        "absent": [],
    }


_GRADED_DE = """\
country: DE
name: Germany
families:
  demand-balances: {grade: B, detail: {jrc-idees: A, eurostat-balances: B}}
  gas-h2-co2: {grade: D, detail: {scigrid-gas-network: D}}
datasets:
  jrc-idees: {grade: A, detail: JRC-IDEES workbook}
  eurostat-balances: {grade: B, detail: national rows}
  scigrid-gas-network: {grade: D, detail: no pipes}
  orphan-set: {grade: D}
fleet_evidence: {plants: 10}
"""


def _graded(deps: TurnDeps, tmp_path: Path) -> TurnDeps:
    root = tmp_path / "knowledge"
    shutil.copytree(FIXTURE_TREE, root)
    card = root / "models" / "alpha" / "data_quality" / "countries" / "DE.yaml"
    card.write_text(_GRADED_DE)
    deps.knowledge = Registry.open(root).knowledge("alpha")
    return deps


async def test_data_quality_lists_family_grades_and_the_absent_datasets(
    deps: TurnDeps, tmp_path: Path
) -> None:
    card = await knowledge_tools.get_data_quality(
        run_context(_graded(deps, tmp_path)), "DE"
    )

    assert card == {
        "country": "DE",
        "name": "Germany",
        "families": {"demand-balances": "B", "gas-h2-co2": "D"},
        "absent": [
            {
                "dataset": "scigrid-gas-network",
                "family": "gas-h2-co2",
                "detail": "no pipes",
            },
            {"dataset": "orphan-set", "family": None, "detail": None},
        ],
    }


async def test_data_quality_drills_down_into_one_family(
    deps: TurnDeps, tmp_path: Path
) -> None:
    card = await knowledge_tools.get_data_quality(
        run_context(_graded(deps, tmp_path)), "DE", "demand-balances"
    )

    assert card == {
        "country": "DE",
        "name": "Germany",
        "family": "demand-balances",
        "grade": "B",
        "datasets": [
            {"dataset": "jrc-idees", "grade": "A", "detail": "JRC-IDEES workbook"},
            {"dataset": "eurostat-balances", "grade": "B", "detail": "national rows"},
        ],
    }


async def test_data_quality_unknown_family_names_the_families(
    deps: TurnDeps, tmp_path: Path
) -> None:
    with pytest.raises(ModelRetry, match="demand-balances, gas-h2-co2"):
        await knowledge_tools.get_data_quality(
            run_context(_graded(deps, tmp_path)), "DE", "grid"
        )


@pytest.mark.parametrize("code", ["deu", "d", "", "Germany"])
async def test_data_quality_rejects_non_iso2_codes(deps: TurnDeps, code: str) -> None:
    with pytest.raises(ModelRetry, match="two-letter"):
        await knowledge_tools.get_data_quality(run_context(deps), code)


async def test_data_quality_unknown_country_is_retryable(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="FR"):
        await knowledge_tools.get_data_quality(run_context(deps), "fr")


# --- quantities -------------------------------------------------------------


async def test_get_quantity_returns_the_quantity_and_the_models_recipe(
    deps: TurnDeps,
) -> None:
    found = await knowledge_tools.get_quantity(run_context(deps), "system-cost")

    assert found["quantity"]["columns"] == ["component", "cost", "value"]
    assert found["recipe"]["how"] == "capital cost times capacity"
    assert "def system_cost" in found["recipe"]["code"]
    assert "note" not in found


async def test_get_quantity_notes_a_quantity_the_model_has_no_recipe_for(
    deps: TurnDeps,
) -> None:
    found = await knowledge_tools.get_quantity(run_context(deps), "wind-share")

    assert found["recipe"] is None
    assert found["note"] == "alpha has no recipe for this quantity."


async def test_get_quantity_without_a_model_gives_the_quantity_only(
    deps: TurnDeps,
) -> None:
    deps.knowledge = fixture_knowledge(None)

    found = await knowledge_tools.get_quantity(run_context(deps), "system-cost")

    assert found["recipe"] is None
    assert found["note"] == "No model is bound, so there is no recipe."


async def test_get_quantity_unknown_id_is_retryable(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="No quantity 'nope'"):
        await knowledge_tools.get_quantity(run_context(deps), "nope")


# --- input figures ----------------------------------------------------------


async def test_get_input_figures_returns_the_models_files(
    deps: TurnDeps, tmp_path: Path
) -> None:
    root = tmp_path / "knowledge"
    shutil.copytree(FIXTURE_TREE, root)
    (root / "models" / "alpha" / "inputs" / "grids.yaml").write_text(
        "id: grids\ntitle: Grids\nfiles:\n"
        "  - path: resources/{run}/base.csv\n    source: grid\n"
        "    shows: The grid\n    question: Where?\n"
        "    query: {variable: s_nom}\n"
    )
    deps.knowledge = Registry.open(root).knowledge("alpha")

    rows = await knowledge_tools.get_input_figures(run_context(deps))

    assert rows == [
        {
            "path": "resources/{run}/base.csv",
            "source": "grid",
            "shows": "The grid",
            "question": "Where?",
            "query": {"variable": "s_nom"},
        }
    ]


# --- card index -------------------------------------------------------------


def test_card_index_lists_each_general_card_under_its_kind_in_id_order() -> None:
    text = knowledge_tools.card_index(fixture_knowledge())

    lines = [line for line in text.splitlines() if line.startswith("- ")]
    assert lines == [
        (
            "- alpha: Onshore wind expansion — How much onshore wind does the model "
            "build and where?"
        ),
        (
            "- beta: Hydrogen network build-out — How does the hydrogen network grow "
            "when pipelines are allowed? [no alpha section]"
        ),
        (
            "- electricity-load [demand]: Electricity load — Hourly electricity demand "
            "per node and how it is scaled."
        ),
        (
            "- hydro [generation_conversion]: Hydro reservoirs and pumped storage — "
            "Hydro capacity and inflow, with its own take for every model."
        ),
        (
            "- wind [generation_conversion]: Onshore and offshore wind generators — "
            "Where wind generators come from, which config keys size them, and how "
            "to read their capacity factors."
        ),
        (
            "- dir: Curtailment share by carrier (diagnostic) — Divides curtailed "
            "energy by available energy per carrier over the full horizon."
        ),
        (
            "- flat: Compare optimal capacity across scenarios (comparison) — Reads "
            "optimal capacity per carrier from two solved networks and reports the "
            "difference."
        ),
    ]
    assert text.index("Topics:") < text.index("Carriers:") < text.index("Methods:")
    assert "alpha" in text


def test_card_index_marks_the_cards_the_model_does_not_cover(
    deps: TurnDeps, tmp_path: Path
) -> None:
    text = knowledge_tools.card_index(bind(deps, tmp_path, "beta").knowledge)

    marked = [line for line in text.splitlines() if line.endswith("[no beta section]")]
    assert [line[2:].split(":")[0] for line in marked] == [
        "electricity-load [demand]",
        "hydro [generation_conversion]",
        "dir",
        "flat",
    ]
    assert text.startswith("Card index for beta (pinned at ")


def test_card_index_points_a_pointer_card_at_its_target(tmp_path: Path) -> None:
    root = tmp_path / "knowledge"
    shutil.copytree(FIXTURE_TREE, root)
    hydro = root / "models/alpha/carriers/generation_conversion/hydro.md"
    hydro.write_text("---\npart_of: wind\n---\n")

    text = knowledge_tools.card_index(Registry.open(root).knowledge("alpha"))

    lines = [line for line in text.splitlines() if line.startswith("- hydro ")]
    assert lines == [
        "- hydro [generation_conversion]: Hydro reservoirs and pumped storage → wind"
    ]


def test_card_index_without_a_model_is_the_general_tree() -> None:
    text = knowledge_tools.card_index(fixture_knowledge(None))

    ids = [line[2:].split(":")[0] for line in text.splitlines() if line[:2] == "- "]
    assert ids == [
        "alpha",
        "beta",
        "electricity-load [demand]",
        "hydro [generation_conversion]",
        "wind [generation_conversion]",
        "dir",
        "flat",
    ]
    assert text.startswith("Card index, general tree only")
    assert "[no " not in text


def test_trigger_cuts_at_the_first_sentence_end() -> None:
    assert knowledge_tools._trigger("First one.  Second\n one.") == "First one."


def test_trigger_keeps_an_abbreviation_inside_the_sentence() -> None:
    text = "Scales demand, e.g. the heat load. Then more."
    assert knowledge_tools._trigger(text) == "Scales demand, e.g. the heat load."


def test_trigger_caps_an_overlong_sentence_at_a_word_boundary() -> None:
    text = " ".join(["word"] * 60) + "."

    trigger = knowledge_tools._trigger(text, cap=40)

    assert len(trigger) <= 40
    assert trigger.endswith("word…")


def test_index_instructions_absent_without_a_handle() -> None:
    assert knowledge_tools.index_instructions(run_context(bare_deps())) is None


async def test_index_drops_with_a_warning_on_a_malformed_card(
    deps: TurnDeps, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    root = tmp_path / "knowledge"
    shutil.copytree(FIXTURE_TREE, root)
    (root / "general" / "topics" / "broken.md").write_text("---\nid: broken\n---\n")
    deps.knowledge = Registry.open(root).knowledge("alpha")

    assert knowledge_tools.index_instructions(run_context(deps)) is None
    assert "card index" in caplog.text


@pytest.mark.parametrize(
    ("name", "args"),
    [("get_data_quality", ("DE",)), ("get_input_figures", ()), ("find_runs", ())],
)
async def test_per_model_tools_error_without_a_model(
    deps: TurnDeps, name: str, args: tuple[str, ...]
) -> None:
    deps.knowledge = fixture_knowledge(None)

    with pytest.raises(ModelRetry, match="No model is bound"):
        await getattr(knowledge_tools, name)(run_context(deps), *args)


async def test_list_models_returns_the_registry_rows_and_the_default(
    deps: TurnDeps,
) -> None:
    settings_override(
        app={"knowledge_dir": str(FIXTURE_TREE), "default_model": "alpha"}
    )

    rows = await knowledge_tools.list_models(run_context(deps))

    entry = Registry.open(FIXTURE_TREE).models()[0]
    assert rows == [
        {**ModelSummary.from_entry(entry).model_dump(mode="json"), "default": True}
    ]
    assert rows[0]["id"] == "alpha"
    assert rows[0]["pinned_ref"] == entry.manifest.workflow.pinned_ref


async def test_list_models_is_available_without_a_model(deps: TurnDeps) -> None:
    deps.knowledge = fixture_knowledge(None)

    rows = await knowledge_tools.list_models(run_context(deps))

    assert [row["id"] for row in rows] == ["alpha"]
    assert rows[0]["default"] is False
