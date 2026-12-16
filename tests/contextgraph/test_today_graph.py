"""Today's assistant written as a context graph loads and has the expected shape."""

from __future__ import annotations

from pathlib import Path

import pytest

from contextgraph import Graph, NodeKind, load_graph

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "contextgraph"

MAIN = ("chat", "scoping", "bundle", "findings")
SUBAGENTS = ("bundle_review", "diagnosis")
JOBS = ("study_run", "adhoc_run", "workflow_clone")


@pytest.fixture(scope="module")
def today() -> Graph:
    return load_graph(FIXTURES / "today")


def test_the_graph_has_every_node(today: Graph) -> None:
    assert today.ids == {*MAIN, *SUBAGENTS, *JOBS}


def test_entries_are_free_chat_and_scoping(today: Graph) -> None:
    assert today.entries == ("chat", "scoping")


def test_node_kinds(today: Graph) -> None:
    assert {n: today.kind(n) for n in today.ids} == {
        **dict.fromkeys(MAIN, NodeKind.INTERACTIVE),
        **dict.fromkeys(SUBAGENTS, NodeKind.AUTONOMOUS),
        **dict.fromkeys(JOBS, NodeKind.JOB),
    }


def test_only_jobs_have_no_prose(today: Graph) -> None:
    assert {n for n in today.ids if today.prose(n) is None} == set(JOBS)


def test_model_spawns_block_except_the_monitors(today: Graph) -> None:
    non_blocking = {
        edge.target
        for node_id in today.ids
        if today.kind(node_id) is not NodeKind.JOB
        for edge in today.spawn_edges(node_id)
        if not edge.blocking
    }
    assert non_blocking == {"adhoc_run", "workflow_clone"}
