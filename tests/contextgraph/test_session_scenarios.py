"""Whole sessions over the session fixture, and a session carried across a store."""

from __future__ import annotations

import json
from typing import NamedTuple

from contextgraph import (
    Engine,
    Graph,
    InMemoryStore,
    Outcome,
    Refusal,
    Session,
    SessionState,
    StepStatus,
    WaitFor,
)
from tests.support.contextgraph import at_plan, refusal_of


class Walk(NamedTuple):
    """The ids a walk of the example session needs to carry between stages."""

    plan: str
    run_branch: str
    run_step: str


def reach_run(session: Session) -> Walk:
    """Steps 1 to 4: lookup, `home` twice, `plan`, then a blocking `run` and a wait."""
    lookup_branch = session.spawn("s1", "lookup", {"query": "grid"})
    session.write("s1", "study_type", "capacity")
    home_again = session.take_next("s1", "home")
    session.report(session.branch(lookup_branch).step_ids[0], {"found": "x"})
    plan = session.take_next(home_again, "plan", {"study_type": "capacity"})
    run_branch = session.spawn(plan, "run")
    session.wait(plan, WaitFor.BRANCH)
    return Walk(plan, run_branch, session.branch(run_branch).step_ids[0])


def retry_run(session: Session, walk: Walk) -> str:
    """Step 5, first half: `run` fails and retries. Return the new run step."""
    session.write(walk.run_step, "result", "failed")
    return session.take_next(walk.run_step, "run")


def finish_run(session: Session, walk: Walk, run_step: str) -> None:
    """Steps 5 and 6, the rest: `run` succeeds, `summarise` reports, `plan` goes on."""
    session.write(run_step, "result", "ok")
    summarise = session.take_next(run_step, "summarise")
    session.report(summarise, {"summary": "done"})
    session.take_next(walk.plan, "home")


def test_the_example_session(session: Session) -> None:
    lookup_branch = session.spawn("s1", "lookup", {"query": "grid"})
    lookup_step = session.branch(lookup_branch).step_ids[0]
    session.write("s1", "study_type", "capacity")
    session.append("s1", "thread of s1")
    second_home = session.take_next("s1", "home")
    assert session.step(second_home).node_id == "home"
    assert session.step("s1").status is StepStatus.CLOSED

    landed_on = session.report(lookup_step, {"found": "x"})
    assert landed_on == second_home
    assert session.step("s1").reports == ()
    assert session.step(second_home).reports[0].fields == {"found": "x"}

    assert set(session.available(second_home).next) == {"home", "plan"}
    session.append(second_home, "thread of s2")
    plan = session.take_next(second_home, "plan", {"study_type": "capacity"})
    received = session.step(plan).received
    assert received.fields == {"study_type": "capacity"}
    assert session.step(plan).thread == ()

    run_branch = session.spawn(plan, "run")
    assert refusal_of(session.take_next, plan, "home") == (
        Refusal.BLOCKED_BY_SIDE_BRANCH
    )
    session.wait(plan, WaitFor.BRANCH)
    assert session.holder() == plan
    session.append(plan, "still chatting")

    first_run = session.branch(run_branch).step_ids[0]
    session.write(first_run, "result", "failed")
    second_run = session.take_next(first_run, "run")
    session.write(second_run, "result", "ok")
    summarise = session.take_next(second_run, "summarise")
    session.report(summarise, {"summary": "done"})

    step = session.step(plan)
    assert step.status is StepStatus.ACTIVE
    assert step.reports[-1].outcome is Outcome.DONE
    assert step.reports[-1].fields == {"summary": "done"}
    assert session.branch(run_branch).scope == {"result": "ok"}
    last = session.take_next(plan, "home")
    assert session.step(last).received.fields == {}
    assert session.holder() == last


def test_a_blocking_interactive_branch_takes_the_conversation_and_gives_it_back(
    session: Session,
) -> None:
    plan = at_plan(session)
    confirm_branch = session.spawn(plan, "confirm")
    confirm = session.branch(confirm_branch).step_ids[0]
    session.wait(plan, WaitFor.BRANCH)
    assert session.holder() == confirm

    session.report(confirm, {"approved": True})
    assert session.holder() == plan
    assert session.step(plan).status is StepStatus.ACTIVE
    assert session.step(plan).reports[0].fields == {"approved": True}


def test_the_user_cancels_a_nested_branch(session: Session) -> None:
    top = session.spawn("s1", "lookup", {"query": "a"})
    top_step = session.branch(top).step_ids[0]
    nested = session.spawn(top_step, "lookup", {"query": "b"})
    nested_step = session.branch(nested).step_ids[0]

    session.cancel(nested)

    assert session.branch(nested).report.outcome is Outcome.CANCELLED
    assert session.step(nested_step).status is StepStatus.CLOSED
    assert session.step(top_step).reports[0].outcome is Outcome.CANCELLED
    assert session.branch(top).report is None
    assert session.step(top_step).status is StepStatus.ACTIVE


def test_a_dead_run_writes_a_failed_report(session: Session) -> None:
    plan = at_plan(session)
    run_branch = session.spawn(plan, "run")
    session.wait(plan, WaitFor.BRANCH)

    landed_on = session.fail(run_branch, "the solver crashed")

    assert landed_on == plan
    report = session.step(plan).reports[0]
    assert report.outcome is Outcome.FAILED
    assert report.note == "the solver crashed"
    assert session.step(plan).status is StepStatus.ACTIVE


def test_a_session_carried_through_json_finishes_as_an_uninterrupted_one(
    graph: Graph,
) -> None:
    straight = Engine(graph, InMemoryStore()).start("home", session_id="carried")
    walk = reach_run(straight)
    finish_run(straight, walk, retry_run(straight, walk))

    first = Engine(graph, InMemoryStore()).start("home", session_id="carried")
    walk = reach_run(first)
    dumped = first.state.model_dump_json()
    assert first.branch(walk.run_branch).report is None

    store = InMemoryStore()
    store.create(SessionState.model_validate_json(dumped))
    fresh = Engine(graph, store)
    resumed = fresh.open("carried")
    finish_run(resumed, walk, retry_run(resumed, walk))

    assert resumed.state == straight.state


def test_holder_survives_a_round_trip_that_sorts_the_branch_keys(
    graph: Graph, session: Session
) -> None:
    at = at_plan(session)
    for _ in range(10):
        session.spawn(at, "confirm")
    before = session.holder()
    text = json.dumps(json.loads(session.state.model_dump_json()), sort_keys=True)
    store = InMemoryStore()
    store.create(SessionState.model_validate_json(text))
    assert Engine(graph, store).open(session.id).holder() == before
