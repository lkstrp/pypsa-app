"""Conditions read declared project facts, fresh from a caller-supplied provider."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from contextgraph import Engine, Facts, InMemoryStore, Refusal, load_graph
from tests.support.contextgraph import refusal_of

if TYPE_CHECKING:
    from pydantic import JsonValue

    from contextgraph import Session

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "contextgraph"


class StubFacts:
    """A dict provider that records every call."""

    def __init__(self, **values: JsonValue) -> None:
        self.values = values
        self.calls: list[tuple[str, str]] = []

    def __call__(self, session_id: str, name: str) -> JsonValue:
        self.calls.append((session_id, name))
        return self.values[name]


@pytest.fixture(scope="module")
def graph():
    return load_graph(FIXTURES / "revised")


def _start(graph, provider: StubFacts | None) -> Session:
    return Engine(graph, InMemoryStore(), provider).start("home")


def test_a_fact_flips_an_edge_in_available_and_for_take_next(graph) -> None:
    facts = StubFacts(ready=False)
    session = _start(graph, facts)
    assert session.available("s1").next == ()
    assert refusal_of(session.take_next, "s1", "ship") is Refusal.CONDITION_FALSE

    facts.values["ready"] = True
    assert session.available("s1").next == ("ship",)

    facts.values["ready"] = False
    assert session.available("s1").next == ()

    facts.values["ready"] = True
    session.take_next("s1", "ship")


def test_the_provider_is_called_with_the_session_id(graph) -> None:
    facts = StubFacts(ready=True)
    session = _start(graph, facts)
    session.available("s1")
    assert facts.calls == [(session.id, "ready")]


def test_a_reopened_session_keeps_the_provider(graph) -> None:
    facts = StubFacts(ready=True)
    engine = Engine(graph, InMemoryStore(), facts)
    session = engine.start("home")
    assert engine.open(session.id).available("s1").next == ("ship",)


def test_an_undeclared_fact_is_refused_by_available_and_take_next(graph) -> None:
    session = _start(graph, StubFacts(ready=True, secret=True))
    session.take_next("s1", "ship")
    before = session.state
    assert refusal_of(session.available, "s2") is Refusal.FACT_UNDECLARED
    assert refusal_of(session.take_next, "s2", "home") is Refusal.FACT_UNDECLARED
    assert session.state == before


def test_without_a_provider_reading_a_fact_is_refused(graph) -> None:
    session = _start(graph, None)
    before = session.state
    assert refusal_of(session.available, "s1") is Refusal.NO_FACT_PROVIDER
    assert refusal_of(session.take_next, "s1", "ship") is Refusal.NO_FACT_PROVIDER
    assert session.state == before


def test_each_check_calls_the_provider_again(graph) -> None:
    facts = StubFacts(ready=True)
    session = _start(graph, facts)
    session.available("s1")
    session.available("s1")
    session.take_next("s1", "ship")
    assert len(facts.calls) == 3


def test_a_fact_value_is_a_copy(graph) -> None:
    stored: JsonValue = {"items": [1]}
    facts = Facts(("bag",), lambda _s, _n: stored, "s")
    value = facts["bag"]
    assert isinstance(value, dict)
    value["items"] = []
    assert stored == {"items": [1]}


def _plain(graph) -> Session:
    return Engine(graph, InMemoryStore(), StubFacts(ready=False)).start("home")


def test_unset_removes_a_key_and_an_absent_key_is_fine(graph) -> None:
    session = _plain(graph)
    session.write("s1", "draft", "a")
    session.unset("s1", "draft")
    assert session.branch("main").scope == {}
    session.unset("s1", "draft")
    assert session.branch("main").scope == {}


def test_unset_refuses_an_undeclared_key_and_saves_nothing(graph) -> None:
    session = _plain(graph)
    session.write("s1", "draft", "a")
    before = session.state
    assert refusal_of(session.unset, "s1", "other") is Refusal.SCOPE_KEY_UNDECLARED
    assert session.state == before


def test_unset_refuses_a_closed_step_and_saves_nothing(graph) -> None:
    facts = StubFacts(ready=True)
    session = _start(graph, facts)
    session.write("s1", "draft", "a")
    session.take_next("s1", "ship")
    before = session.state
    assert refusal_of(session.unset, "s1", "draft") is Refusal.STEP_CLOSED
    assert session.state == before


def test_a_blocking_done_report_fills_the_mapped_key(graph) -> None:
    session = _plain(graph)
    branch = session.spawn("s1", "check")
    assert "verdict" not in session.branch("main").scope
    session.report("s2", {"verdict": "ok", "detail": "unmapped"})
    assert session.branch(branch).report is not None
    assert session.branch("main").scope == {"verdict": "ok"}


def test_a_nonblocking_report_after_the_spawner_moved_on_still_copies(graph) -> None:
    session = Engine(graph, InMemoryStore(), StubFacts(ready=True)).start("home")
    scan = session.spawn("s1", "scan")
    session.take_next("s1", "ship")
    session.report("s2", {"count": 3})
    assert session.branch(scan).report is not None
    assert session.branch("main").scope == {"tally": 3}


def test_a_failed_or_cancelled_branch_copies_nothing(graph) -> None:
    session = _plain(graph)
    first = session.spawn("s1", "check")
    session.fail(first, "broke")
    second = session.spawn("s1", "scan")
    session.cancel(second)
    assert session.branch("main").scope == {}


def test_a_condition_over_a_mapped_key_flips_when_the_report_lands(graph) -> None:
    session = _plain(graph)
    session.spawn("s1", "check")
    session.report("s2", {"verdict": "bad"})
    assert session.available("s1").next == ()
    session.spawn("s1", "check")
    session.report("s3", {"verdict": "ok"})
    assert session.available("s1").next == ("wrap",)


def test_a_done_report_without_a_mapped_field_clears_the_key(tmp_path: Path) -> None:
    files = {
        "home.py": "from contextgraph import Interactive, Next, Spawn\n"
        "node = Interactive(id='home', entry=True, reads=('k',),\n"
        "    next=(Next('home'),),\n"
        "    spawn=(Spawn('side', blocking=False, into={'x': 'k'}),))\n",
        "side.py": "from contextgraph import Autonomous, Fields, Next\n"
        "class Done(Fields):\n    x: int\n"
        "node = Autonomous(id='side', report=Done, next=(Next('other'),))\n",
        "other.py": "from contextgraph import Fields, Job\n"
        "class Done(Fields):\n    y: int\n"
        "node = Job(id='other', report=Done)\n",
        "home.md": "home\n",
        "side.md": "side\n",
    }
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    session = Engine(load_graph(tmp_path), InMemoryStore()).start("home")
    session.spawn("s1", "side")
    session.report("s2", {"x": 1})
    assert session.branch("main").scope == {"k": 1}
    session.spawn("s1", "side")
    session.take_next("s3", "other")
    session.report("s4", {"y": 2})
    assert session.branch("main").scope == {}
