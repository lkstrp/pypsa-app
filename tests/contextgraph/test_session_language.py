"""Conditions read declared project facts, fresh from a caller-supplied provider."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from contextgraph import (
    CallStatus,
    Engine,
    Facts,
    InMemoryStore,
    Outcome,
    Refusal,
    load_graph,
)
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


def test_a_condition_flips_when_a_blocking_report_lands(graph) -> None:
    session = _plain(graph)
    session.spawn("s1", "check")
    assert session.view("s1").calls["check"].status is CallStatus.PENDING
    session.report("s2", {"verdict": "bad"})
    assert session.view("s1").calls["check"].fields["verdict"] == "bad"
    assert session.available("s1").next == ()
    session.spawn("s1", "check")
    session.report("s3", {"verdict": "ok"})
    assert session.available("s1").next == ("wrap",)


def test_a_failed_or_cancelled_call_has_no_fields_in_the_view(graph) -> None:
    session = _plain(graph)
    session.fail(session.spawn("s1", "check"), "broke")
    call = session.view("s1").calls["check"]
    assert (call.status, dict(call.fields)) == (CallStatus.FAILED, {})
    assert session.available("s1").next == ()
    session.cancel(session.spawn("s1", "scan"))
    assert session.view("s1").calls["scan"].status is CallStatus.CANCELLED


def test_a_nonblocking_report_lands_in_the_spawners_view(graph) -> None:
    session = _plain(graph)
    session.spawn("s1", "scan")
    session.report("s2", {"count": 3})
    assert dict(session.view("s1").calls["scan"].fields) == {"count": 3}


def test_a_call_the_spawner_leaves_behind_is_cancelled(graph) -> None:
    session = Engine(graph, InMemoryStore(), StubFacts(ready=True)).start("home")
    scan = session.spawn("s1", "scan")
    session.take_next("s1", "ship")
    report = session.branch(scan).report
    assert report is not None
    assert report.outcome is Outcome.CANCELLED
    assert session.view("s1").calls["scan"].status is CallStatus.CANCELLED
    assert session.view("s3").calls == {}


def test_cancelling_a_blocking_call_shows_in_both_views() -> None:
    session = Engine(load_graph(FIXTURES / "session"), InMemoryStore()).start("home")
    session.write("s1", "study_type", "capacity")
    plan = session.take_next("s1", "plan", {"study_type": "capacity"})
    run = session.spawn(plan, "run")
    run_step = session.branch(run).step_ids[0]
    lookup = session.spawn(run_step, "lookup", {"query": "q"})
    session.cancel(run)
    assert session.view(plan).calls["run"].status is CallStatus.CANCELLED
    assert session.view(run_step).calls["lookup"].status is CallStatus.CANCELLED
    assert session.branch(lookup).report is not None
