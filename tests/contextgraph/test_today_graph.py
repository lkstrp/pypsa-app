"""Today's assistant written as a context graph loads and has the expected shape."""

from __future__ import annotations

from pathlib import Path

import pytest

from contextgraph import Graph, NodeKind, load_graph

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "contextgraph"

MAIN = ("chat", "scoping", "bundle", "findings")
SUBAGENTS = ("bundle_review", "diagnosis")
JOBS = ("study_run", "adhoc_run", "workflow_clone", "close")


@pytest.fixture(scope="module")
def today() -> Graph:
    return load_graph(FIXTURES / "today")


def test_the_graph_has_every_node(today: Graph) -> None:
    assert today.ids == {*MAIN, *SUBAGENTS, *JOBS}


def test_chat_is_the_only_entry(today: Graph) -> None:
    assert today.entries == ("chat",)


def test_the_shared_helper_modules_are_not_nodes(today: Graph) -> None:
    assert "_reports" not in today.ids
    assert "_conditions" not in today.ids


def test_the_edges(today: Graph) -> None:
    def edges(node_id: str) -> dict[str, tuple[str, ...]]:
        return {
            "next": tuple(e.target for e in today.next_edges(node_id)),
            "spawn": tuple(e.target for e in today.spawn_edges(node_id)),
        }

    assert edges("chat") == {
        "next": ("chat",),
        "spawn": ("scoping", "adhoc_run", "workflow_clone", "diagnosis"),
    }
    assert edges("scoping") == {"next": ("bundle",), "spawn": ("workflow_clone",)}
    assert edges("bundle") == {
        "next": ("scoping", "findings"),
        "spawn": ("bundle_review", "study_run"),
    }
    assert edges("findings") == {
        "next": ("bundle", "close"),
        "spawn": ("diagnosis",),
    }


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
