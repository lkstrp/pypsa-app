"""The chat graph's `watch` job and the watch handles its main nodes carry."""

from __future__ import annotations

import pytest

from contextgraph import NodeKind
from contextgraph.nodes import handle_fields
from pypsa_app.backend.agent.next_tools import next_tools
from pypsa_app.backend.agent.primary import FAMILIES
from pypsa_app.backend.agent.spawn import spawn_tools
from pypsa_app.backend.graph._watch import Watching, WatchReport
from pypsa_app.backend.services.assistant.graph import chat_graph

MAIN_NODES = ("chat", "study_scope", "study_bundle", "study_results")


def test_the_watch_node_is_a_job_that_reports_a_watch_report() -> None:
    node = chat_graph().node("watch")

    assert node.kind is NodeKind.JOB
    assert node.report is WatchReport
    assert callable(node.run)


@pytest.mark.parametrize("node_id", MAIN_NODES)
def test_every_main_node_spawns_watch_without_blocking(node_id: str) -> None:
    graph = chat_graph()

    (edge,) = [e for e in graph.spawn_edges(node_id) if e.target == "watch"]

    assert edge.blocking is False
    assert edge.report is WatchReport


@pytest.mark.parametrize("node_id", MAIN_NODES)
def test_every_main_node_accepts_a_tuple_of_watch_handles(node_id: str) -> None:
    accepts = chat_graph().node(node_id).accepts

    assert accepts is not None
    assert issubclass(accepts, Watching)
    assert handle_fields(accepts)["watches"].many is True


def test_no_watch_tool_reaches_the_model() -> None:
    graph = chat_graph()

    for node_id in MAIN_NODES:
        assert "watch" not in spawn_tools(graph, node_id, FAMILIES).tools
        assert "watch" not in next_tools(graph, node_id).tools


@pytest.mark.parametrize(("node_id", "target"), [("chat", "study_scope")])
def test_no_watches_property_reaches_the_model(node_id: str, target: str) -> None:
    graph = chat_graph()
    tool = next_tools(graph, node_id).tools[target]

    schema = tool.tool_def.parameters_json_schema

    assert "watches" not in schema["properties"]
    assert "topic" in schema["properties"]
