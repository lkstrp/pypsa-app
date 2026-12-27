"""The engine applies checked changes to a stored session, or refuses by reason."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from contextgraph import (
    Engine,
    Fields,
    InMemoryStore,
    Outcome,
    Refusal,
    Session,
    StepStatus,
    Via,
    WaitFor,
    load_graph,
)
from contextgraph.session import _check_fields
from tests.support.contextgraph import at_plan, lookup, refusal_of, run_branch

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "contextgraph"

# start and open


def test_start_opens_the_first_step_on_main(session: Session) -> None:
    step = session.step("s1")
    assert (step.node_id, step.branch_id, step.status) == (
        "home",
        "main",
        StepStatus.ACTIVE,
    )
    assert step.received.via is Via.START
    assert session.branch("main").step_ids == ("s1",)


def test_start_keeps_fields_and_note(engine: Engine) -> None:
    session = engine.start("home", note="hello")
    assert session.step("s1").received.note == "hello"


def test_start_at_a_node_that_is_not_an_entry_is_refused(engine: Engine) -> None:
    assert refusal_of(engine.start, "plan") == Refusal.NOT_ENTRY
    assert refusal_of(engine.start, "nowhere") == Refusal.NOT_ENTRY


def test_start_checks_fields_against_accepts(engine: Engine) -> None:
    assert refusal_of(engine.start, "home", {"x": 1}) == Refusal.FIELDS_MISMATCH


def test_open_returns_the_same_session(engine: Engine, session: Session) -> None:
    session.write("s1", "study_type", "capacity")
    assert engine.open(session.id).state == session.state


def test_open_unknown_session_raises_key_error(engine: Engine) -> None:
    with pytest.raises(KeyError):
        engine.open("nope")


def test_sessions_get_distinct_ids(engine: Engine) -> None:
    assert engine.start("home").id != engine.start("home").id


# fork


def test_fork_starts_on_a_copy_of_one_step(engine: Engine, session: Session) -> None:
    step_id = session.take_next(at_plan(session), "home", note="back")
    session.write(step_id, "study_type", "capacity")

    forked = engine.fork(session.id, step_id)

    assert forked.id != session.id
    step = forked.step("s1")
    assert (step.node_id, step.branch_id, step.status) == (
        "home",
        "main",
        StepStatus.ACTIVE,
    )
    assert step.received.note == "back"
    assert step.values == {"study_type": "capacity"}
    assert forked.branch("main").step_ids == ("s1",)


def test_fork_needs_no_entry_node(engine: Engine, session: Session) -> None:
    plan = at_plan(session)

    forked = engine.fork(session.id, plan, session_id="copy")

    assert forked.id == "copy"
    assert forked.step("s1").node_id == "plan"
    assert forked.step("s1").received.fields == {"study_type": "capacity"}


def test_fork_of_an_unknown_step_raises_key_error(
    engine: Engine, session: Session
) -> None:
    with pytest.raises(KeyError):
        engine.fork(session.id, "s9")


# next


def test_take_next_closes_the_step_and_opens_one_on_the_branch(
    session: Session,
) -> None:
    new = session.take_next("s1", "home", note="again")
    assert new == "s2"
    assert session.step("s1").status is StepStatus.CLOSED
    step = session.step(new)
    assert (step.node_id, step.branch_id, step.status) == (
        "home",
        "main",
        StepStatus.ACTIVE,
    )
    assert step.received.via is Via.NEXT
    assert step.received.note == "again"
    assert session.branch("main").step_ids == ("s1", "s2")


def test_take_next_hands_over_validated_fields(session: Session) -> None:
    new = at_plan(session)
    assert session.step(new).received.fields == {"study_type": "capacity"}
    assert session.view(new).received == {"study_type": "capacity"}


def test_take_next_to_a_target_that_is_not_an_edge_is_refused(
    session: Session,
) -> None:
    assert refusal_of(session.take_next, "s1", "run") == Refusal.NOT_AN_EDGE


def test_take_next_with_a_false_condition_is_refused(session: Session) -> None:
    assert refusal_of(session.take_next, "s1", "plan") == Refusal.CONDITION_FALSE


def test_take_next_with_fields_that_do_not_validate_is_refused(
    session: Session,
) -> None:
    session.write("s1", "study_type", "capacity")
    assert refusal_of(session.take_next, "s1", "plan") == Refusal.FIELDS_MISMATCH
    assert (
        refusal_of(session.take_next, "s1", "plan", {"study_type": 3})
        == Refusal.FIELDS_MISMATCH
    )
    assert (
        refusal_of(session.take_next, "s1", "plan", {"study_type": "a", "x": 1})
        == Refusal.FIELDS_MISMATCH
    )


def test_fields_for_a_node_without_accepts_are_refused(session: Session) -> None:
    assert (
        refusal_of(session.take_next, "s1", "home", {"x": 1}) == Refusal.FIELDS_MISMATCH
    )


def test_a_refused_call_changes_nothing(session: Session) -> None:
    before = session.state
    refusal_of(session.take_next, "s1", "plan")
    assert session.state == before


def test_take_next_on_a_closed_step_is_refused(session: Session) -> None:
    session.take_next("s1", "home")
    assert refusal_of(session.take_next, "s1", "home") == Refusal.STEP_CLOSED


def test_conditions_read_the_steps_values(session: Session) -> None:
    assert session.available("s1").next == ("home",)
    session.write("s1", "study_type", "capacity")
    assert session.available("s1").next == ("home", "plan")


# spawn


def test_spawn_leaves_the_step_open_and_gives_the_brief_only(
    session: Session,
) -> None:
    session.write("s1", "study_type", "capacity")
    session.append("s1", "a chat message")
    branch_id = session.spawn("s1", "lookup", {"query": "wind"}, note="go")
    assert branch_id == "b1"
    assert session.step("s1").status is StepStatus.ACTIVE
    branch = session.branch(branch_id)
    assert (branch.parent_id, branch.spawning_step_id, branch.blocking) == (
        "main",
        "s1",
        False,
    )
    assert session.step(branch.step_ids[0]).values == {}
    assert session.step("s1").values == {"study_type": "capacity"}
    first = session.step(branch.step_ids[0])
    assert first.id == "s2"
    assert first.node_id == "lookup"
    assert first.received.via is Via.SPAWN
    assert first.received.fields == {"query": "wind"}
    assert first.received.note == "go"
    assert session.thread(first.id) == ()


def test_spawn_of_a_non_edge_is_refused(session: Session) -> None:
    assert refusal_of(session.spawn, "s1", "run") == Refusal.NOT_AN_EDGE


def test_spawn_with_bad_fields_is_refused(session: Session) -> None:
    assert refusal_of(session.spawn, "s1", "lookup") == Refusal.FIELDS_MISMATCH


def test_spawn_on_a_closed_step_is_refused(session: Session) -> None:
    session.take_next("s1", "home")
    assert refusal_of(session.spawn, "s1", "lookup", {"query": "q"}) == (
        Refusal.STEP_CLOSED
    )


# step values


def test_write_lands_on_the_steps_values(session: Session) -> None:
    session.write("s1", "study_type", "capacity")
    assert session.step("s1").values == {"study_type": "capacity"}
    assert session.view("s1").values == {"study_type": "capacity"}


def test_the_next_step_starts_with_empty_values(session: Session) -> None:
    session.write("s1", "study_type", "capacity")
    second = session.take_next("s1", "home")
    assert session.step(second).values == {}
    assert session.step("s1").values == {"study_type": "capacity"}


def test_a_side_step_writes_only_its_own_values(session: Session) -> None:
    at, _, run_step = run_branch(session)
    session.write(run_step, "result", "ok")
    assert session.step(run_step).values == {"result": "ok"}
    assert session.step("s1").values == {"study_type": "capacity"}
    assert session.step(at).values == {}


def test_a_refused_write_saves_nothing(session: Session) -> None:
    before = session.state
    assert refusal_of(session.write, "s1", "result", "ok") == Refusal.WRITE_UNDECLARED
    assert refusal_of(session.write, "s1", "study_type", float("nan")) == (
        Refusal.NON_FINITE
    )
    assert session.state == before


def test_write_on_a_closed_step_is_refused(session: Session) -> None:
    session.take_next("s1", "home")
    assert refusal_of(session.write, "s1", "study_type", "x") == Refusal.STEP_CLOSED


def test_append_adds_to_the_thread_and_needs_an_unclosed_step(
    session: Session,
) -> None:
    session.append("s1", "one")
    session.append("s1", {"two": 2})
    assert session.thread("s1") == ("one", {"two": 2})
    session.take_next("s1", "home")
    assert refusal_of(session.append, "s1", "late") == Refusal.STEP_CLOSED
    assert session.thread("s1") == ("one", {"two": 2})
    assert session.thread("s2") == ()


@pytest.mark.parametrize(
    "value", [float("inf"), float("-inf"), float("nan"), [1.0, {"x": float("nan")}]]
)
def test_a_non_finite_number_is_refused_and_saves_nothing(
    session: Session, value: object
) -> None:
    before = session.state
    assert refusal_of(session.append, "s1", value) == Refusal.NON_FINITE
    assert refusal_of(session.write, "s1", "study_type", value) == Refusal.NON_FINITE
    assert session.state == before
    session.wait("s1", WaitFor.EVENT)
    waiting = session.state
    assert refusal_of(session.deliver, "s1", value) == Refusal.NON_FINITE
    assert session.state == waiting


def test_checked_fields_with_a_non_finite_number_are_refused() -> None:
    class Measured(Fields):
        value: float

    assert _check_fields(Measured, {"value": 1.5}, "m") == {"value": 1.5}
    assert refusal_of(_check_fields, Measured, {"value": float("inf")}, "m") == (
        Refusal.NON_FINITE
    )


def test_checked_any_fields_with_a_non_finite_number_are_refused() -> None:
    class Loose(Fields):
        value: Any

    assert refusal_of(_check_fields, Loose, {"value": float("inf")}, "m") == (
        Refusal.NON_FINITE
    )


def test_the_retry_edge_makes_a_new_step_on_the_same_node(session: Session) -> None:
    _, _, run_step = run_branch(session)
    session.write(run_step, "result", "failed")
    assert session.available(run_step).next == ("run",)
    again = session.take_next(run_step, "run")
    assert session.step(again).node_id == "run"
    session.write(again, "result", "ok")
    assert session.available(again).next == ("summarise",)


# report


def test_report_on_main_is_refused(session: Session) -> None:
    assert refusal_of(session.report, "s1") == Refusal.MAIN_CANNOT_REPORT


def test_report_at_a_node_that_cannot_report_is_refused(session: Session) -> None:
    _, _, run_step = run_branch(session)
    assert refusal_of(session.report, run_step) == Refusal.NOT_REPORTABLE
    assert session.available(run_step).can_report is False


def test_report_fields_must_match_the_report_model(session: Session) -> None:
    _, step = lookup(session, "s1")
    assert refusal_of(session.report, step) == Refusal.FIELDS_MISMATCH
    assert refusal_of(session.report, step, {"found": 1}) == Refusal.FIELDS_MISMATCH


def test_non_blocking_report_lands_on_the_open_spawning_step(
    session: Session,
) -> None:
    branch_id = session.spawn("s1", "lookup", {"query": "q"})
    lookup_step = session.branch(branch_id).step_ids[0]
    landed = session.report(lookup_step, {"found": "yes"}, note="n")
    assert landed == "s1"
    report = session.step("s1").reports[0]
    assert (report.branch_id, report.outcome, report.fields, report.note) == (
        branch_id,
        Outcome.DONE,
        {"found": "yes"},
        "n",
    )
    assert report.step_id == lookup_step
    assert session.step(lookup_step).status is StepStatus.CLOSED
    assert session.branch(branch_id).report == report


def test_blocking_report_lands_on_the_spawning_step(session: Session) -> None:
    at = at_plan(session)
    confirm_branch = session.spawn(at, "confirm")
    confirm_step = session.branch(confirm_branch).step_ids[0]
    assert session.report(confirm_step, {"approved": True}) == at
    assert session.step(at).reports[0].fields == {"approved": True}
    assert session.step(at).status is StepStatus.ACTIVE


def test_a_reported_step_cannot_report_again(session: Session) -> None:
    _, step = lookup(session, "s1")
    session.report(step, {"found": "x"})
    assert refusal_of(session.report, step, {"found": "x"}) == Refusal.STEP_CLOSED


def test_moves_on_a_waiting_step_are_refused(session: Session) -> None:
    _, step_id = lookup(session, "s1")
    session.wait(step_id, WaitFor.USER)
    assert refusal_of(session.report, step_id, {"found": "x"}) == Refusal.STEP_WAITING
    assert refusal_of(session.take_next, step_id, "x") == Refusal.STEP_WAITING
    assert refusal_of(session.spawn, step_id, "x") == Refusal.STEP_WAITING
    session.append(step_id, "a waiting step can still chat")


# blocking


def test_an_open_blocking_branch_holds_next_and_report(session: Session) -> None:
    at = at_plan(session)
    assert session.available(at).next == ("home",)
    run_id = session.spawn(at, "run")
    assert session.available(at).next == ()
    assert session.available(at).spawn == ("run", "confirm")
    assert refusal_of(session.take_next, at, "home") == Refusal.BLOCKED_BY_SIDE_BRANCH
    run_step = session.branch(run_id).step_ids[0]
    session.write(run_step, "result", "ok")
    summarise = session.take_next(run_step, "summarise")
    session.report(summarise, {"summary": "done"})
    assert session.available(at).next == ("home",)
    session.take_next(at, "home")


def test_a_non_blocking_branch_does_not_hold_next(session: Session) -> None:
    session.spawn("s1", "lookup", {"query": "q"})
    assert session.available("s1").next == ("home",)
    session.take_next("s1", "home")


# cancelling descendants


def test_report_cancels_open_non_blocking_descendants_depth_first(
    session: Session,
) -> None:
    reporting = session.spawn("s1", "lookup", {"query": "r"})
    reporting_step = session.branch(reporting).step_ids[0]
    near = session.spawn(reporting_step, "lookup", {"query": "a"})
    near_step = session.branch(near).step_ids[0]
    far = session.spawn(near_step, "lookup", {"query": "b"})
    session.report(reporting_step, {"found": "x"})

    for branch_id in (near, far):
        branch = session.branch(branch_id)
        assert branch.report is not None
        assert branch.report.outcome is Outcome.CANCELLED
        assert session.step(branch.step_ids[0]).status is StepStatus.CLOSED
    # Each cancelled report lands on the step that spawned its call.
    assert [r.branch_id for r in session.step(near_step).reports] == [far]
    assert [r.branch_id for r in session.step(reporting_step).reports] == [near]
    assert [r.branch_id for r in session.step("s1").reports] == [reporting]


def test_report_leaves_branches_that_are_not_its_descendants_open(
    session: Session,
) -> None:
    sibling = session.spawn("s1", "lookup", {"query": "q"})
    reporting = session.spawn("s1", "lookup", {"query": "r"})
    reporting_step = session.branch(reporting).step_ids[0]
    deep = session.spawn(reporting_step, "lookup", {"query": "deep"})
    session.report(reporting_step, {"found": "x"})
    assert session.branch(deep).report is not None
    assert session.branch(deep).report.outcome is Outcome.CANCELLED
    # The sibling is not a descendant of the reporting branch, so it stays open.
    assert session.branch(sibling).report is None


# holder


def test_holder_is_the_main_step_at_first(session: Session) -> None:
    assert session.holder() == "s1"


def test_holder_follows_the_latest_blocking_branch_to_an_interactive_step(
    session: Session,
) -> None:
    at = at_plan(session)
    session.spawn(at, "run")
    assert session.holder() == at
    confirm_branch = session.spawn(at, "confirm")
    confirm_step = session.branch(confirm_branch).step_ids[0]
    assert session.holder() == confirm_step
    session.report(confirm_step, {"approved": True})
    assert session.holder() == at


def test_holder_ignores_non_blocking_branches(session: Session) -> None:
    session.spawn("s1", "lookup", {"query": "q"})
    assert session.holder() == "s1"


class _AliasingStore:
    """Keeps state objects by reference, as a conforming store may."""

    def __init__(self) -> None:
        self.states: dict[str, Any] = {}

    def create(self, state: Any) -> None:
        self.states[state.session_id] = state

    def load(self, session_id: str) -> Any:
        return self.states[session_id]

    def update(self, session_id: str, change: Any) -> Any:
        state, result = change(self.states[session_id])
        self.states[session_id] = state
        return result


def test_a_view_cannot_change_stored_state_on_an_aliasing_store(
    graph: Any,
) -> None:
    session = Engine(graph, _AliasingStore()).start("home")
    session.write("s1", "study_type", [1])
    before = session.state.model_dump()
    view = session.view("s1")
    view.values["study_type"].append(2)  # what a condition could do
    with pytest.raises(TypeError):
        view.values["other"] = 1  # type: ignore[index]
    assert session.state.model_dump() == before


def test_view_of_an_unknown_step_raises_key_error(session: Session) -> None:
    with pytest.raises(KeyError):
        session.view("nope")


@pytest.mark.parametrize("container", [set, frozenset])
def test_checked_set_fields_with_a_non_finite_number_are_refused(
    container: type,
) -> None:
    class Bag(Fields):
        value: set[float] | frozenset[float]

    assert refusal_of(
        _check_fields, Bag, {"value": container([float("inf")])}, "m"
    ) == (Refusal.NON_FINITE)


# entered


def test_entered_reads_how_each_step_began(session: Session) -> None:
    _, side = lookup(session, "s1")
    plan = at_plan(session)

    assert session.entered("s1") == (Via.START, None)
    assert session.entered(plan) == (Via.NEXT, "s1")
    assert session.entered(side) == (Via.SPAWN, "s1")


def test_a_fork_of_a_handed_over_step_entered_by_start(
    engine: Engine, session: Session
) -> None:
    forked = engine.fork(session.id, at_plan(session))

    assert forked.step("s1").received.via is Via.NEXT
    assert forked.entered("s1") == (Via.START, None)


# facts


def test_facts_reads_each_declared_fact_once() -> None:
    read: list[str] = []

    def provider(_session_id: str, name: str) -> bool:
        read.append(name)
        return True

    graph = load_graph(FIXTURES / "revised")
    session = Engine(graph, InMemoryStore(), provider).start("home")

    assert session.facts("s1") == {"ready": True}
    assert read == ["ready"]


def test_facts_of_a_node_that_declares_none_is_empty(session: Session) -> None:
    assert session.facts("s1") == {}
