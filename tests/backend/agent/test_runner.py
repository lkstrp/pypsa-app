"""The model runner builds one agent per graph node and refuses a broken node."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from contextgraph import Graph, NodeKind, load_graph
from pypsa_app.backend.agent import stage_tools
from pypsa_app.backend.agent.primary import FAMILIES
from pypsa_app.backend.agent.runner import (
    ModelRunner,
    NodeBuildError,
    build_runners,
    runner_for,
    runners,
)
from pypsa_app.backend.agent.tree import TreeError
from pypsa_app.backend.services.assistant.job_runner import JobRunner
from tests.support.graph_folder import graph_folder

if TYPE_CHECKING:
    from pathlib import Path


def test_runners_hold_the_chat_agent() -> None:
    chat = runner_for("chat")

    assert isinstance(chat, ModelRunner)
    assert set(chat.agents) == {
        "chat",
        "study_scope",
        "study_bundle",
        "study_results",
        "diagnosis",
        "bundle_review",
    }
    assert runners()[NodeKind.INTERACTIVE] is chat


def test_a_node_gets_its_own_agent_per_kind(tmp_path: Path) -> None:
    graph = graph_folder(tmp_path, home=("stage",), side=("stage",))

    built = build_runners(graph)

    model_runner = built[NodeKind.INTERACTIVE]
    assert isinstance(model_runner, ModelRunner)
    assert set(model_runner.agents) == {"home", "side"}
    assert model_runner.agents["home"] is not model_runner.agents["side"]
    assert built[NodeKind.AUTONOMOUS] is model_runner


def test_an_unknown_family_names_the_node(tmp_path: Path) -> None:
    graph = graph_folder(tmp_path, home=("stage", "nonesuch"))

    with pytest.raises(NodeBuildError, match=r"^node 'home': .*nonesuch"):
        build_runners(graph)


def test_two_families_sharing_a_tool_name_the_node(tmp_path: Path) -> None:
    clash = SimpleNamespace(
        toolset=SimpleNamespace(id="feedback", tools=stage_tools.toolset.tools),
    )
    families = tuple(clash if f.toolset.id == "feedback" else f for f in FAMILIES)
    graph = graph_folder(tmp_path, side=("stage", "feedback"))

    with pytest.raises(
        NodeBuildError, match=r"^node 'side': .*(show_on_stage|arrange_stage)"
    ):
        build_runners(graph, families=families)


def test_an_autonomous_node_without_prose_names_the_node(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph = graph_folder(tmp_path, home=("stage",), side=("stage",))
    monkeypatch.setattr(
        Graph, "prose", lambda self, node_id: None if node_id == "side" else "x"
    )

    with pytest.raises(NodeBuildError, match=r"^node 'side': .*prose"):
        build_runners(graph)


def test_a_family_without_tree_text_names_the_node(tmp_path: Path) -> None:
    tree = SimpleNamespace(family_ids=frozenset())
    graph = graph_folder(tmp_path, home=("stage",))

    with pytest.raises(NodeBuildError, match=r"^node 'home': .*no text"):
        build_runners(graph, tree=tree)


def _graph_with_job(tmp_path: Path, run: str) -> Graph:
    graph_folder(tmp_path, home=("stage",))
    (tmp_path / "side.py").write_text(
        "from _reports import Done\nfrom contextgraph import Job\n"
        "def run(job):\n    return None\n"
        f"node = Job(id='side', report=Done, description='A job.', run={run})\n"
    )
    (tmp_path / "side.md").unlink()
    return load_graph(tmp_path)


def test_a_job_node_gets_the_job_runner(tmp_path: Path) -> None:
    graph = _graph_with_job(tmp_path, "run")

    built = build_runners(graph)

    assert isinstance(built[NodeKind.JOB], JobRunner)
    assert isinstance(built[NodeKind.INTERACTIVE], ModelRunner)


def test_a_job_node_without_a_callable_run_fails_the_build(tmp_path: Path) -> None:
    graph = _graph_with_job(tmp_path, "None")

    with pytest.raises(NodeBuildError, match=r"^node 'side': .*run"):
        build_runners(graph)


def test_the_chat_graph_has_a_job_runner_and_turns_still_get_a_step_runner() -> None:
    assert isinstance(runners()[NodeKind.JOB], JobRunner)
    assert isinstance(runner_for("chat"), ModelRunner)


def test_a_build_error_is_a_tree_error() -> None:
    assert issubclass(NodeBuildError, TreeError)


def test_a_family_text_without_a_family_is_refused(tmp_path: Path) -> None:
    ids = frozenset(f.toolset.id for f in FAMILIES)
    tree = SimpleNamespace(family_ids=ids | {"ghost"})
    graph = graph_folder(tmp_path, home=("stage",))

    with pytest.raises(TreeError, match=r"files without a family \['ghost'\]"):
        build_runners(graph, tree=tree)


def test_a_family_without_text_is_refused_even_when_no_node_uses_it(
    tmp_path: Path,
) -> None:
    orphan = SimpleNamespace(toolset=SimpleNamespace(id="orphan", tools={}))
    graph = graph_folder(tmp_path, home=("stage",))

    with pytest.raises(TreeError, match=r"families without a file \['orphan'\]"):
        build_runners(graph, families=(*FAMILIES, orphan))


def test_an_autonomous_node_with_a_spawn_edge_is_refused(tmp_path: Path) -> None:
    graph_folder(tmp_path, home=("stage",), side=("stage",))
    (tmp_path / "side.py").write_text(
        "from _reports import Done\n"
        "from contextgraph import Autonomous, Spawn\n"
        "node = Autonomous(id='side', report=Done, tools=('stage',),\n"
        "    description='Does a side job.',\n"
        "    spawn=(Spawn('leaf', blocking=False, report=Done),))\n"
    )
    (tmp_path / "leaf.py").write_text(
        "from _reports import Done\n"
        "from contextgraph import Autonomous\n"
        "node = Autonomous(id='leaf', report=Done, tools=('stage',),\n"
        "    description='Does a leaf job.')\n"
    )
    (tmp_path / "leaf.md").write_text("Leaf prose.\n")
    graph = load_graph(tmp_path)

    with pytest.raises(NodeBuildError, match=r"^node 'side': .*cannot spawn"):
        build_runners(graph)
