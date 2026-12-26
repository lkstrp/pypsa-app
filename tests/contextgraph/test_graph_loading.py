"""A folder of node files loads into a `Graph`, or fails naming every node and rule."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from contextgraph import (
    CallStatus,
    CallView,
    Facts,
    Graph,
    GraphError,
    Interactive,
    NodeKind,
    Rule,
    StepView,
    load_graph,
)

if TYPE_CHECKING:
    from pydantic import JsonValue

_NO_FACTS = Facts((), None, "s")
_EMPTY = StepView(received={}, values={}, calls={})
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "contextgraph"


def _view(
    values: dict[str, JsonValue] | None = None,
    calls: dict[str, CallView] | None = None,
) -> StepView:
    return StepView(received={}, values=values or {}, calls=calls or {})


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
    assert condition(_view(values={"study_type": "capacity"}), _NO_FACTS) is True
    assert condition(_EMPTY, _NO_FACTS) is False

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
    ("broken-bad-tier", {(Rule.NODE_FILE, "home")}),
    ("broken-no-node", {(Rule.NODE_FILE, "home")}),
    ("broken-not-a-node", {(Rule.NODE_FILE, "home")}),
    ("broken-duplicate-id", {(Rule.UNIQUE_IDS, "home")}),
    ("broken-dangling-edge", {(Rule.EDGE_TARGET, "home")}),
    ("broken-no-entry", {(Rule.ENTRY, "<graph>")}),
    ("broken-main-not-interactive", {(Rule.MAIN_BRANCH, "work")}),
    ("broken-main-dead-end", {(Rule.MAIN_BRANCH, "end")}),
    ("broken-spawn-never-reports", {(Rule.REACHES_REPORT, "side")}),
    ("broken-nonblocking-interactive", {(Rule.BLOCKING_SPAWN, "home")}),
    ("broken-missing-prose", {(Rule.PROSE_FILE, "home")}),
    ("broken-job-with-prose", {(Rule.PROSE_FILE, "work")}),
    ("broken-orphan-prose", {(Rule.PROSE_FILE, "stray")}),
    ("broken-model-with-run", {(Rule.NODE_FILE, "home")}),
    ("broken-malformed-fact", {(Rule.NODE_FILE, "home")}),
    ("broken-report-shape", {(Rule.REPORT_SHAPE, "home")}),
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
    folder.mkdir(exist_ok=True)
    for name, text in files.items():
        (folder / name).write_text(text)
    return folder


def test_every_check_reports_in_one_error(tmp_path: Path) -> None:
    folder = _write(
        tmp_path,
        {
            "home.py": "from contextgraph import Fields, Interactive, Next, Spawn\n"
            "class A(Fields):\n    a: str\n"
            "node = Interactive(id='home', next=(Next('home'),),\n"
            "    spawn=(Spawn('side', blocking=False, report=A),))\n",
            "side.py": "from contextgraph import Autonomous, Fields\n"
            "class B(Fields):\n    b: str\n"
            "node = Autonomous(id='side', report=B)\n",
            "side.md": "side\n",
        },
    )
    with pytest.raises(GraphError) as caught:
        load_graph(folder)
    assert {(v.rule, v.node) for v in caught.value.violations} == {
        (Rule.ENTRY, "<graph>"),
        (Rule.REPORT_SHAPE, "home"),
        (Rule.PROSE_FILE, "home"),
    }


def test_nonblocking_spawn_catches_an_interactive_grandchild(tmp_path: Path) -> None:
    folder = _write(
        tmp_path,
        {
            "_reports.py": "from contextgraph import Fields\n"
            "class Done(Fields):\n    ok: bool\n"
            "class Answer(Fields):\n    answer: str\n",
            "home.py": "from _reports import Done\n"
            "from contextgraph import Interactive, Next, Spawn\n"
            "node = Interactive(id='home', entry=True, next=(Next('home'),),\n"
            "    spawn=(Spawn('side', blocking=False, report=Done),))\n",
            "side.py": "from _reports import Answer, Done\n"
            "from contextgraph import Autonomous, Spawn\n"
            "node = Autonomous(id='side', report=Done,\n"
            "    spawn=(Spawn('ask', blocking=True, report=Answer),))\n",
            "ask.py": "from _reports import Answer\n"
            "from contextgraph import Interactive\n"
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


def test_a_report_mismatch_two_next_hops_past_the_target_is_caught(
    tmp_path: Path,
) -> None:
    folder = _write(
        tmp_path,
        {
            "_reports.py": "from contextgraph import Fields\n"
            "class Expected(Fields):\n    a: str\n"
            "class Other(Fields):\n    b: str\n",
            "home.py": "from _reports import Expected\n"
            "from contextgraph import Interactive, Next, Spawn\n"
            "node = Interactive(id='home', entry=True, next=(Next('home'),),\n"
            "    spawn=(Spawn('one', blocking=False, report=Expected),))\n",
            "one.py": "from _reports import Expected\n"
            "from contextgraph import Autonomous, Next\n"
            "node = Autonomous(id='one', next=(Next('two'),), report=Expected)\n",
            "two.py": "from contextgraph import Autonomous, Next\n"
            "node = Autonomous(id='two', next=(Next('three'),))\n",
            "three.py": "from _reports import Other\n"
            "from contextgraph import Autonomous\n"
            "node = Autonomous(id='three', report=Other)\n",
            "home.md": "home\n",
            "one.md": "one\n",
            "two.md": "two\n",
            "three.md": "three\n",
        },
    )
    with pytest.raises(GraphError) as caught:
        load_graph(folder)
    assert [(v.rule, v.node) for v in caught.value.violations] == [
        (Rule.REPORT_SHAPE, "home")
    ]
    assert "'three' reports Other" in str(caught.value)


# --- underscore helper modules ------------------------------------------------


def test_helper_module_is_no_node_and_its_condition_works() -> None:
    graph = load_graph(FIXTURES / "revised")
    assert graph.ids == {"home", "ship", "check", "scan", "wrap"}
    condition = graph.next_edges("home")[0].when
    assert condition is not None
    assert condition(_view(values={"specs": "settled"}), _NO_FACTS) is True
    assert condition(_EMPTY, _NO_FACTS) is False
    verified = graph.next_edges("home")[2].when
    assert verified is not None
    check = CallView("b1", CallStatus.DONE, {"verdict": "ok"})
    assert verified(_view(calls={"check": check}), _NO_FACTS) is True
    for call in (
        CallView("b1", CallStatus.DONE, {"verdict": "bad"}),
        CallView("b1", CallStatus.FAILED, {}),
        CallView("b1", CallStatus.PENDING, {}),
    ):
        assert verified(_view(calls={"check": call}), _NO_FACTS) is False
    assert verified(_EMPTY, _NO_FACTS) is False


def test_each_folder_gets_its_own_helper(tmp_path: Path) -> None:
    first = load_graph(FIXTURES / "revised")
    folder = _write(
        tmp_path,
        {
            "_conditions.py": "def specs_settled(view, facts):\n    return True\n",
            "home.py": "from _conditions import specs_settled\n"
            "from contextgraph import Interactive, Next\n"
            "node = Interactive(id='home', entry=True,\n"
            "    next=(Next('home', when=specs_settled),))\n",
            "home.md": "home\n",
        },
    )
    second = load_graph(folder)
    first_when = first.next_edges("home")[0].when
    second_when = second.next_edges("home")[0].when
    assert first_when is not None
    assert second_when is not None
    assert first_when(_EMPTY, _NO_FACTS) is False
    assert second_when(_EMPTY, _NO_FACTS) is True
    assert "_conditions" not in sys.modules


def test_broken_helper_is_a_node_file_violation(tmp_path: Path) -> None:
    folder = _write(
        tmp_path,
        {
            "_conditions.py": "raise RuntimeError('boom')\n",
            "home.py": "from contextgraph import Interactive, Next\n"
            "node = Interactive(id='home', entry=True, next=(Next('home'),))\n",
            "home.md": "home\n",
        },
    )
    with pytest.raises(GraphError) as caught:
        load_graph(folder)
    assert {(v.rule, v.node) for v in caught.value.violations} == {
        (Rule.NODE_FILE, "_conditions")
    }


def test_node_description_defaults_to_empty_and_loads(tmp_path: Path) -> None:
    folder = _write(
        tmp_path,
        {
            "home.py": "from contextgraph import Interactive, Next\n"
            "node = Interactive(id='home', entry=True, next=(Next('home'),),\n"
            "    description='Where it starts.')\n",
            "home.md": "home\n",
        },
    )
    assert load_graph(folder).node("home").description == "Where it starts."
    assert Interactive(id="x").description == ""


_DIGEST_FILES = {
    "_conditions.py": "def always(view, facts):\n    return True\n",
    "home.py": "from _conditions import always\n"
    "from contextgraph import Interactive, Next\n"
    "node = Interactive(id='home', entry=True,\n"
    "    next=(Next('home', when=always),))\n",
    "home.md": "home\n",
}


def test_digest_is_the_same_for_the_same_files_anywhere(tmp_path: Path) -> None:
    here = _write(tmp_path / "here", _DIGEST_FILES)
    there = _write(tmp_path / "there", _DIGEST_FILES)
    first = load_graph(here).digest
    assert len(first) == 64
    assert load_graph(here).digest == first
    assert load_graph(there).digest == first


@pytest.mark.parametrize("name", ["home.py", "_conditions.py", "home.md"])
def test_digest_changes_with_an_edit(tmp_path: Path, name: str) -> None:
    folder = _write(tmp_path, _DIGEST_FILES)
    before = load_graph(folder).digest
    (folder / name).write_text(_DIGEST_FILES[name] + "\n", encoding="utf-8")
    assert load_graph(folder).digest != before
