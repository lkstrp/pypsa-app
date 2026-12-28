"""The served graph definition and its hash."""

import shutil
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from contextgraph import load_graph
from pypsa_app.backend.models import AgentModel
from pypsa_app.backend.services.assistant.graph import GRAPH_DIR
from pypsa_app.backend.services.assistant.graph_definition import (
    describe_graph,
    graph_hash,
)
from pypsa_app.backend.services.assistant.node_models import loaded_definition
from tests.support.agent_llm import seed_agent_models

NODE_IDS = [
    "bundle_review",
    "chat",
    "diagnosis",
    "study_bundle",
    "study_change",
    "study_results",
    "study_scope",
    "watch",
]


def test_nodes_carry_their_declarations_and_prose() -> None:
    definition = describe_graph(load_graph(GRAPH_DIR))

    assert [n.id for n in definition.nodes] == NODE_IDS
    nodes = {n.id: n for n in definition.nodes}
    scope = nodes["study_scope"]
    assert (scope.kind, scope.entry, scope.title, scope.tier) == (
        "interactive",
        False,
        "Scope",
        "standard",
    )
    assert scope.accepts is not None
    assert scope.accepts.name == "StudyStart"
    assert "topic" in scope.accepts.fields
    assert scope.facts == ["specs_ready", "study_controls", "exec_available"]
    assert nodes["study_change"].title == "Change"
    assert "study_specs" in scope.tools
    assert scope.prose
    assert nodes["chat"].entry
    assert nodes["diagnosis"].report is not None
    assert nodes["diagnosis"].report.name == "DiagnosisReport"
    watch = nodes["watch"]
    assert (watch.kind, watch.tier, watch.prose) == ("job", None, None)
    assert all(n.prose for n in definition.nodes if n.kind != "job")
    assert all(n.model is None for n in definition.nodes)


def test_edges_carry_their_condition_and_blocking_flag() -> None:
    definition = describe_graph(load_graph(GRAPH_DIR))

    edges = {(e.source, e.target): e for e in definition.edges}
    assert edges["study_scope", "study_bundle"].condition == "bundle_ready"
    assert edges["study_scope", "study_change"].condition == "change_ready"
    assert edges["study_scope", "study_bundle"].blocking is None
    assert edges["study_scope", "chat"].condition is None
    assert edges["chat", "diagnosis"].type == "spawn"
    assert edges["chat", "diagnosis"].blocking is True
    assert edges["chat", "watch"].blocking is False
    keys = [(e.source, e.type != "next") for e in definition.edges]
    assert keys == sorted(keys)


def test_two_loads_give_one_hash() -> None:
    first, second = load_graph(GRAPH_DIR), load_graph(GRAPH_DIR)

    assert graph_hash(first) == graph_hash(second)
    assert describe_graph(first).hash == graph_hash(first)


@pytest.mark.parametrize("name", ["chat.py", "chat.md"], ids=["node", "prose"])
def test_an_edit_in_a_copied_folder_changes_the_hash(tmp_path: Path, name: str) -> None:
    folder = Path(shutil.copytree(GRAPH_DIR, tmp_path / "graph"))
    before = graph_hash(load_graph(folder))
    assert before == graph_hash(load_graph(GRAPH_DIR))

    with (folder / name).open("a") as file:
        file.write("\n# edited\n")

    assert graph_hash(load_graph(folder)) != before


def test_the_enabled_model_changes_the_model_and_not_the_hash(db: Session) -> None:
    seed_agent_models(db, "model-a")
    first = loaded_definition(db)
    seed_agent_models(db, "model-0")
    db.delete(db.get(AgentModel, "model-a"))
    db.commit()
    second = loaded_definition(db)

    assert {n.model for n in first.nodes if n.kind != "job"} == {"model-a"}
    assert {n.model for n in second.nodes if n.kind != "job"} == {"model-0"}
    assert [n.model for n in first.nodes if n.kind == "job"] == [None]
    assert second.hash == first.hash
