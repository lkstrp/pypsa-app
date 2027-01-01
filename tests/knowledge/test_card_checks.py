"""Citation checks between topics and methods, and references between entries."""

import shutil
from pathlib import Path

import pytest

from knowledge import Knowledge, Registry, default_root
from tests.support.card_checks import citation_errors, reference_errors
from tests.support.knowledge import (
    FIXTURE_TREE,
    add_method_script,
    fixture_knowledge,
)

# A method card whose execution has a `payload` step names a program the app does not
# ship. A new one opens its `## What` with these two strings, the nearest runnable
# analysis between them.
DOES_NOT_RUN = "**Does not run in the app**; the nearest thing that does is "
NOT_SHIPPED = (
    "The scripts and the Snakemake rule file this card names are not shipped with "
    "the app: tell the user so, and write no config, no bundle and no rule file for "
    "this method."
)


def _copy(tmp_path: Path) -> Knowledge:
    shutil.copytree(FIXTURE_TREE, tmp_path / "tree")
    return Registry.open(tmp_path / "tree").knowledge("alpha")


@pytest.fixture
def scripted(tmp_path: Path) -> Knowledge:
    """A writable copy of the fixture tree whose `flat` method ships a script."""
    handle = _copy(tmp_path)
    add_method_script(handle.root)
    return handle


@pytest.mark.parametrize("tree", ["fixture", "shipped"])
def test_the_fixture_and_shipped_trees_have_no_citation_or_reference_errors(
    tree: str,
) -> None:
    handle = (
        fixture_knowledge()
        if tree == "fixture"
        else Registry.open(default_root()).knowledge("pypsa-eur")
    )

    assert citation_errors(handle) == []
    assert reference_errors(handle) == []


def test_a_shipped_method_without_its_program_opens_with_the_note() -> None:
    registry = Registry.open(default_root())
    payload_cards = {
        f"{method.id}/{model.manifest.id}": " ".join(method.prose["What"].split())
        for model in registry.models()
        for method in registry.knowledge(model.manifest.id).methods()
        if method.section
        and any(step.get("kind") == "payload" for step in method.section.execution)
    }
    unmarked = [
        card
        for card, what in payload_cards.items()
        if not (what.startswith(DOES_NOT_RUN) and NOT_SHIPPED in what)
    ]

    assert payload_cards
    assert unmarked == []


def test_a_cited_method_that_is_missing_names_the_topic(tmp_path: Path) -> None:
    handle = _copy(tmp_path)
    (handle.root / "general" / "methods" / "flat.md").unlink()
    errors = citation_errors(handle)
    assert any(e.startswith("topics/alpha/alpha: method flat:") for e in errors), errors


def test_an_uncited_method_names_the_method(tmp_path: Path) -> None:
    handle = _copy(tmp_path)
    for kind in ("general", "models/alpha"):
        text = (handle.root / kind / "methods" / "dir.md").read_text()
        (handle.root / kind / "methods" / "orphan.md").write_text(
            text.replace("id: dir", "id: orphan", 1)
        )
    assert citation_errors(handle) == ["methods/orphan/alpha: not cited by any topic"]


def test_reference_errors_name_each_broken_reference(tmp_path: Path) -> None:
    handle = _copy(tmp_path)
    topic = handle.root / "general" / "topics" / "beta.md"
    topic.write_text(
        topic.read_text().replace(
            "when_to_use:",
            "analysis: gone\nquantities: [{id: system-cost}, {id: nope}]\nwhen_to_use:",
        )
    )

    assert reference_errors(handle) == [
        "topics/beta: quantity nope is not a quantity",
        "topics/beta: analysis gone is not a method",
    ]


FITTING = """analysis: flat
quantities: [{id: system-cost}]
user_inputs:
- {kind: number, key: site_heat, question: How much heat?, default: 40}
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
when_to_use:"""


def _answer(handle: Knowledge, answer: str) -> None:
    topic = handle.root / "general" / "topics" / "beta.md"
    topic.write_text(topic.read_text().replace("when_to_use:", answer))


def test_a_topic_that_fits_the_script_of_its_analysis_has_no_errors(
    scripted: Knowledge,
) -> None:
    handle = scripted
    _answer(handle, FITTING)

    assert reference_errors(handle) == []


def test_a_topic_that_departs_from_the_script_names_each_departure(
    scripted: Knowledge,
) -> None:
    handle = scripted
    _answer(
        handle,
        FITTING.replace("quantities: [{id: system-cost}]", "quantities: []")
        .replace("key: site_heat", "key: site_size")
        .replace("columns: [metric, value]", "columns: [metric, unit]")
        .replace("results/cash_flow.csv", "cash_flow.csv"),
    )

    assert reference_errors(handle) == [
        "topics/beta: user input site_size is not an input of flat_program.py",
        "topics/beta: flat_program.py reads system-cost, which the topic does not list",
        "topics/beta: deliverable verdict: verdict.csv has no column unit",
        (
            "topics/beta: deliverable cash: analysis/cash_flow.csv is not an output "
            "of flat_program.py"
        ),
    ]


def test_a_chart_column_the_script_does_not_write_is_named(scripted: Knowledge) -> None:
    handle = scripted
    _answer(
        handle,
        FITTING.replace(
            "{x: year, value: total}", "{x: year, value: sum, series: kind}"
        ).replace("facet: case", "facet: run"),
    )

    assert reference_errors(handle) == [
        "topics/beta: deliverable cash: cash_flow.csv has no column kind",
        "topics/beta: deliverable cash: cash_flow.csv has no column sum",
        "topics/beta: deliverable cash: cash_flow.csv has no column run",
    ]


def test_a_script_that_does_not_load_is_a_reference_error(
    scripted: Knowledge,
) -> None:
    handle = scripted
    (handle.root / "general" / "methods" / "flat_program.py").unlink()

    (error,) = reference_errors(handle)
    assert error == (
        "methods/flat: The knowledge card 'methods/flat' names the script "
        "flat_program.py, which is not beside it"
    )


def test_two_topics_ask_one_key_with_one_question(tmp_path: Path) -> None:
    handle = _copy(tmp_path)
    add_method_script(handle.root)
    _answer(handle, FITTING)
    alpha = handle.root / "general" / "topics" / "alpha.md"
    same = (
        "user_inputs:\n"
        "- {kind: number, key: site_heat, question: How much heat?, default: 40}\n"
        "when_to_use:"
    )
    alpha.write_text(alpha.read_text().replace("when_to_use:", same))
    assert reference_errors(handle) == []

    alpha.write_text(alpha.read_text().replace("default: 40", "default: 50"))
    assert reference_errors(handle) == [
        "topics/beta: user input site_heat differs from the one topics/alpha asks"
    ]
