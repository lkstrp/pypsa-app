"""The reader against the model trees shipped as package data.

A card edit that adds a field the models reject, or drops one they need, fails
here before it ships.
"""

import pytest
from pydantic import TypeAdapter

from knowledge import CARRIER_BOOKS, Registry, default_root
from pypsa_app.backend.agent.knowledge_tools import ask_draft
from pypsa_app.backend.schemas.chart_inputs import GeometryQuery, GridQuery, TableQuery
from pypsa_app.backend.schemas.charts import TableChart
from pypsa_app.backend.schemas.questions import QuestionDraft
from pypsa_app.backend.services.study import asks
from pypsa_app.backend.services.study.specs import KEYS
from tests.support.knowledge import real_knowledge

MODELS = Registry.open(default_root()).ids()


@pytest.mark.parametrize("model", MODELS)
def test_every_card_kind_parses_for_the_model(model: str):
    handle = real_knowledge(model)

    assert handle.topics()
    carriers = handle.carriers()
    assert {carrier.book for carrier in carriers} == set(CARRIER_BOOKS)
    for carrier in carriers:
        assert carrier.covered, carrier.id
        assert carrier.section is not None
        assert carrier.section.boundary, carrier.id
    assert handle.methods()
    countries = default_root() / "models" / model / "data_quality" / "countries"
    scorecards = sorted(countries.glob("*.yaml"))
    assert scorecards
    for path in scorecards:
        assert handle.data_quality(path.stem).country == path.stem


@pytest.mark.parametrize("model", MODELS)
def test_run_files_sit_where_the_workflow_writes_solved_networks(model: str):
    template = Registry.open(default_root()).manifest(model).workflow.run.verify
    handle = real_knowledge(model)

    for run in handle.runs():
        assert run.files or run.status != "solved", run.id
        for file in run.files:
            assert file.path == template["solved"].format(
                run_dir=f"{run.id}/", planning_horizons=file.horizon
            ), run.id


@pytest.mark.parametrize("model", MODELS)
def test_every_run_names_a_config_that_resolves(model: str):
    handle = real_knowledge(model)
    configs = {config.id for config in handle.configs()}

    for run in handle.runs():
        assert run.config in configs, run.id
    for config in configs:
        handle.config(config)


@pytest.mark.parametrize("model", MODELS)
def test_the_handle_carries_the_manifest_pin(model: str):
    registry = Registry.open(default_root())

    assert real_knowledge(model).pin == registry.manifest(model).workflow.pinned_ref


@pytest.mark.parametrize("model", MODELS)
def test_input_files_sit_under_the_run_resources(model: str):
    files = real_knowledge(model).input_files()

    assert files
    for file in files:
        assert file.path.startswith("resources/{run}/"), file.path


@pytest.mark.parametrize("model", MODELS)
def test_input_queries_match_the_chart_schemas(model: str):
    schemas = {"grid": GridQuery, "geometry": GeometryQuery, "table": TableQuery}

    for file in real_knowledge(model).input_files():
        schemas[file.source].model_validate(file.query)


@pytest.mark.parametrize("model", MODELS)
def test_a_figure_drawn_from_a_file_is_a_table_chart_of_the_app(model: str):
    for topic in real_knowledge(model).topics():
        for item in topic.deliverables:
            if item.chart is None:
                continue
            TableChart.model_validate(
                {
                    "source": "table",
                    "form": item.chart.form,
                    "files": [item.file],
                    "query": item.chart.query,
                    "facet": item.chart.facet,
                }
            )


@pytest.mark.parametrize("model", MODELS)
def test_every_user_input_is_a_question_card_the_app_accepts(model: str):
    draft = TypeAdapter(QuestionDraft)

    for topic in real_knowledge(model).topics():
        for item in topic.user_inputs:
            card = draft.validate_python(ask_draft(item).model_dump())
            asks._check_draft(card)


@pytest.mark.parametrize("model", MODELS)
def test_no_user_input_takes_the_key_of_a_study_spec(model: str):
    taken = {key.id for key in KEYS}

    for topic in real_knowledge(model).topics():
        assert not taken & {item.key for item in topic.user_inputs}, topic.id
