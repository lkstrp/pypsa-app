"""A folder of node files loads into a `Graph`, or fails naming every node and rule."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from contextgraph import Graph, GraphError, NodeKind, Rule, load_graph

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "contextgraph"


@pytest.fixture(scope="module")
def graph() -> Graph:
    return load_graph(FIXTURES / "valid")


def test_valid_graph_lists_its_nodes(graph: Graph) -> None:
    assert graph.ids == {"home", "plan", "run", "summarise", "investigate"}
    assert graph.entries == ("home",)


def test_valid_graph_answers_kinds(graph: Graph) -> None:
    assert {node_id: graph.kind(node_id) for node_id in graph.ids} == {
        "home": NodeKind.INTERACTIVE,
        "plan": NodeKind.INTERACTIVE,
        "run": NodeKind.JOB,
        "summarise": NodeKind.AUTONOMOUS,
        "investigate": NodeKind.AUTONOMOUS,
    }


def test_valid_graph_answers_edges(graph: Graph) -> None:
    home_next = graph.next_edges("home")
    assert [edge.target for edge in home_next] == ["home", "plan"]
    assert home_next[0].when is None
    condition = home_next[1].when
    assert condition is not None
    assert condition({"study_type": "capacity"}) is True
    assert condition({}) is False

    assert [(e.target, e.blocking) for e in graph.spawn_edges("home")] == [
        ("investigate", False)
    ]
    assert [(e.target, e.blocking) for e in graph.spawn_edges("plan")] == [
        ("run", True)
    ]
    assert [e.target for e in graph.spawn_edges("run")] == ["investigate"]
    assert graph.next_edges("summarise") == ()


def test_valid_graph_answers_node_definitions(graph: Graph) -> None:
    plan = graph.node("plan")
    assert plan.id == "plan"
    assert plan.reads == ("study_type",)
    assert plan.writes == ("plan",)
    assert plan.accepts is not None
    assert set(plan.accepts.model_fields) == {"study_type"}
    assert callable(plan.tools[0])
    assert plan.tools[0]("x") == ["x"]
    report = graph.node("summarise").report
    assert report is not None
    assert set(report.model_fields) == {"summary"}
    assert graph.node("home").report is None


def test_valid_graph_answers_prose(graph: Graph) -> None:
    assert graph.prose("home") == "Prose of the home node.\n"
    assert graph.prose("investigate") == "Prose of the investigate node.\n"
    assert graph.prose("run") is None


@pytest.mark.parametrize(
    "query", ["node", "kind", "next_edges", "spawn_edges", "prose"]
)
def test_unknown_id_raises_key_error(graph: Graph, query: str) -> None:
    with pytest.raises(KeyError):
        getattr(graph, query)("nowhere")


def test_loading_twice_gives_an_equal_graph() -> None:
    first = load_graph(FIXTURES / "valid")
    second = load_graph(FIXTURES / "valid")
    assert first.ids == second.ids
    assert first.entries == second.entries


# --- broken fixtures ---------------------------------------------------------

_BROKEN: list[tuple[str, set[tuple[Rule, str]]]] = [
    ("broken-unknown-argument", {(Rule.NODE_FILE, "home")}),
    ("broken-no-node", {(Rule.NODE_FILE, "home")}),
    ("broken-not-a-node", {(Rule.NODE_FILE, "home")}),
    ("broken-duplicate-id", {(Rule.UNIQUE_IDS, "home")}),
    ("broken-dangling-edge", {(Rule.EDGE_TARGET, "home")}),
    ("broken-no-entry", {(Rule.ENTRY, "<graph>")}),
    ("broken-main-not-interactive", {(Rule.MAIN_BRANCH, "work")}),
    ("broken-main-dead-end", {(Rule.MAIN_BRANCH, "end")}),
    ("broken-spawn-never-reports", {(Rule.REACHES_REPORT, "side")}),
    ("broken-nonblocking-interactive", {(Rule.BLOCKING_SPAWN, "home")}),
    ("broken-unwritten-key", {(Rule.SCOPE_KEY, "home")}),
    ("broken-missing-prose", {(Rule.PROSE_FILE, "home")}),
    ("broken-job-with-prose", {(Rule.PROSE_FILE, "work")}),
    ("broken-orphan-prose", {(Rule.PROSE_FILE, "stray")}),
]


@pytest.mark.parametrize(
    ("fixture_name", "expected"), _BROKEN, ids=[name for name, _ in _BROKEN]
)
def test_broken_fixture_raises_graph_error(
    fixture_name: str, expected: set[tuple[Rule, str]]
) -> None:
    with pytest.raises(GraphError) as caught:
        load_graph(FIXTURES / fixture_name)
    found = {(v.rule, v.node) for v in caught.value.violations}
    assert found == expected
    message = str(caught.value)
    for rule, node in expected:
        assert f"{node}: [{rule.value}]" in message


def test_broken_fixture_directories_are_all_exercised() -> None:
    """Every tests/fixtures/contextgraph/broken-* directory has a case above."""
    on_disk = {p.name for p in FIXTURES.iterdir() if p.name.startswith("broken-")}
    assert on_disk == {name for name, _ in _BROKEN}


def _write(folder: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        (folder / name).write_text(text)
    return folder


def test_every_check_reports_in_one_error(tmp_path: Path) -> None:
    folder = _write(
        tmp_path,
        {
            "home.py": "from contextgraph import Interactive, Next\n"
            "node = Interactive(id='home', reads=('k',), next=(Next('home'),))\n",
        },
    )
    with pytest.raises(GraphError) as caught:
        load_graph(folder)
    assert {(v.rule, v.node) for v in caught.value.violations} == {
        (Rule.ENTRY, "<graph>"),
        (Rule.SCOPE_KEY, "home"),
        (Rule.PROSE_FILE, "home"),
    }


def test_nonblocking_spawn_catches_an_interactive_grandchild(tmp_path: Path) -> None:
    folder = _write(
        tmp_path,
        {
            "home.py": "from contextgraph import Interactive, Next, Spawn\n"
            "node = Interactive(id='home', entry=True, next=(Next('home'),),\n"
            "    spawn=(Spawn('side', blocking=False),))\n",
            "side.py": "from contextgraph import Autonomous, Fields, Spawn\n"
            "class Done(Fields):\n    ok: bool\n"
            "node = Autonomous(id='side', report=Done,\n"
            "    spawn=(Spawn('ask', blocking=True),))\n",
            "ask.py": "from contextgraph import Fields, Interactive\n"
            "class Answer(Fields):\n    answer: str\n"
            "node = Interactive(id='ask', report=Answer)\n",
            "home.md": "home\n",
            "side.md": "side\n",
            "ask.md": "ask\n",
        },
    )
    with pytest.raises(GraphError) as caught:
        load_graph(folder)
    assert {(v.rule, v.node) for v in caught.value.violations} == {
        (Rule.BLOCKING_SPAWN, "home")
    }


_HOME_NODE = (
    "from contextgraph import Interactive, Next\n"
    "node = Interactive(id='home', entry=True, next=(Next('home'),))\n"
)


def test_prose_reads_utf8_under_a_non_utf8_locale(tmp_path: Path) -> None:
    folder = _write(tmp_path, {"home.py": _HOME_NODE})
    (folder / "home.md").write_bytes("Netzentgelt für Übertragung\n".encode())
    script = (
        "import sys\nfrom pathlib import Path\nfrom contextgraph import load_graph\n"
        "print(ascii(load_graph(Path(sys.argv[1])).prose('home')))\n"
    )
    env = {**os.environ, "LC_ALL": "en_US.ISO8859-1", "PYTHONUTF8": "0"}
    out = subprocess.run(
        [sys.executable, "-c", script, str(folder)],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert out == ascii("Netzentgelt für Übertragung\n")


def test_undecodable_markdown_raises_graph_error(tmp_path: Path) -> None:
    folder = _write(tmp_path, {"home.py": _HOME_NODE})
    (folder / "home.md").write_bytes(b"\xff\xfe bad")
    with pytest.raises(GraphError) as caught:
        load_graph(folder)
    assert [(v.rule, v.node) for v in caught.value.violations] == [
        (Rule.NODE_FILE, "home")
    ]
