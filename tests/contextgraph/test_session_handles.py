"""Handles: a non-blocking report lands on the step that holds its call."""

from __future__ import annotations

from pathlib import Path

import pytest

from contextgraph import (
    CallStatus,
    Engine,
    InMemoryStore,
    Outcome,
    Refusal,
    Refused,
    Session,
    SessionState,
    StepStatus,
    WaitFor,
    load_graph,
)
from tests.support.contextgraph import refusal_of

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "contextgraph"


@pytest.fixture(scope="module")
def handles_graph():
    return load_graph(FIXTURES / "handles")


@pytest.fixture
def desk(handles_graph) -> Session:
    return Engine(handles_graph, InMemoryStore()).start("desk")


def _fetch(desk: Session, step_id: str = "s1") -> tuple[str, str]:
    """Spawn a fetch from the step, return its branch id and first step id."""
    branch_id = desk.spawn(step_id, "fetch")
    return branch_id, desk.branch(branch_id).step_ids[0]


def _lose_a_fetch(desk: Session) -> None:
    """Fail a fetch from `s1`, which is what opens the `probe` spawn."""
    desk.fail(desk.spawn("s1", "fetch"), "lost")


def test_a_report_lands_on_its_open_spawner(desk: Session) -> None:
    branch_id, step_id = _fetch(desk)
    assert desk.branch(branch_id).holder_id == "s1"
    landed = desk.report(step_id, {"text": "hi"})
    assert landed == "s1"
    assert desk.step("s1").reports[0].fields == {"text": "hi"}


def test_a_handle_handed_on_once_moves_the_landing(desk: Session) -> None:
    branch_id, step_id = _fetch(desk)
    s3 = desk.take_next("s1", "desk", {"fetch": branch_id})
    assert desk.branch(branch_id).holder_id == s3
    assert desk.branch(branch_id).report is None
    assert desk.report(step_id, {"text": "hi"}) == s3
    assert desk.step(s3).reports[0].outcome is Outcome.DONE
    assert desk.step("s1").reports == ()


def test_a_handle_handed_on_twice_lands_on_the_last_holder(desk: Session) -> None:
    branch_id, step_id = _fetch(desk)
    s3 = desk.take_next("s1", "desk", {"fetch": branch_id})
    s4 = desk.take_next(s3, "desk", {"fetch": branch_id})
    assert desk.branch(branch_id).holder_id == s4
    assert desk.report(step_id, {"text": "hi"}) == s4


def test_a_handed_on_call_that_fails_lands_on_the_new_holder(desk: Session) -> None:
    branch_id, _ = _fetch(desk)
    s3 = desk.take_next("s1", "desk", {"fetch": branch_id})
    assert desk.fail(branch_id, "lost") == s3
    assert desk.step(s3).reports[0].outcome is Outcome.FAILED
    assert desk.step("s1").reports == ()


def test_a_finished_call_can_be_carried_forward(desk: Session) -> None:
    branch_id, step_id = _fetch(desk)
    desk.report(step_id, {"text": "hi"})
    s3 = desk.take_next("s1", "desk", {"fetch": branch_id})
    assert desk.branch(branch_id).holder_id == s3


def test_closing_without_passing_cancels_the_call(desk: Session) -> None:
    branch_id, step_id = _fetch(desk)
    desk.take_next("s1", "desk")
    report = desk.branch(branch_id).report
    assert report is not None
    assert report.outcome is Outcome.CANCELLED
    assert desk.step("s1").reports == (report,)
    assert desk.step(step_id).status is StepStatus.CLOSED


def test_a_passed_call_stays_open_and_the_other_is_cancelled(desk: Session) -> None:
    kept, _ = _fetch(desk)
    dropped = desk.spawn("s1", "tally")
    desk.take_next("s1", "desk", {"fetch": kept})
    assert desk.branch(kept).report is None
    dropped_report = desk.branch(dropped).report
    assert dropped_report is not None
    assert dropped_report.outcome is Outcome.CANCELLED


def test_closing_cancels_the_open_descendants(session: Session) -> None:
    first = session.spawn("s1", "lookup", {"query": "q"})
    second = session.spawn(session.branch(first).step_ids[0], "lookup", {"query": "q"})
    session.take_next("s1", "home")
    assert session.branch(first).report is not None
    report = session.branch(second).report
    assert report is not None
    assert report.outcome is Outcome.CANCELLED


def test_a_tally_handle_in_the_fetch_field_is_refused(desk: Session) -> None:
    tally = desk.spawn("s1", "tally")
    _expect_unchanged(desk, {"fetch": tally})


def test_an_unknown_id_is_refused(desk: Session) -> None:
    _fetch(desk)
    _expect_unchanged(desk, {"fetch": "b99"})


def test_a_blocking_call_has_no_handle(desk: Session) -> None:
    _lose_a_fetch(desk)
    probe = desk.spawn("s1", "probe")
    desk.report(desk.branch(probe).step_ids[0], {"text": "x"})
    _expect_unchanged(desk, {"fetch": probe})


def test_a_call_not_held_by_the_step_is_refused(desk: Session) -> None:
    _lose_a_fetch(desk)
    probe = desk.spawn("s1", "probe")
    probe_step = desk.branch(probe).step_ids[0]
    inner = desk.spawn(probe_step, "fetch")
    desk.report(probe_step, {"text": "x"})
    assert desk.branch(inner).holder_id == probe_step
    _expect_unchanged(desk, {"fetch": inner})


def test_a_duplicate_handle_is_refused(desk: Session) -> None:
    fetch = desk.spawn("s1", "fetch")
    fields = {"fetch": fetch, "refetch": fetch}
    with pytest.raises(Refused, match="is passed twice"):
        desk.take_next("s1", "desk", fields)
    _expect_unchanged(desk, fields)


def _expect_unchanged(desk: Session, fields: dict[str, object]) -> None:
    before = desk.state
    assert refusal_of(desk.take_next, "s1", "desk", fields) == Refusal.HANDLE_MISMATCH
    assert desk.state == before


def test_a_handle_to_start_is_refused(handles_graph) -> None:
    engine = Engine(handles_graph, InMemoryStore())
    assert refusal_of(engine.start, "desk", {"fetch": "b1"}) == Refusal.HANDLE_MISMATCH


def test_a_handle_to_spawn_is_refused(desk: Session) -> None:
    _lose_a_fetch(desk)
    assert (
        refusal_of(desk.spawn, "s1", "probe", {"earlier": "b1"})
        == Refusal.HANDLE_MISMATCH
    )


def test_the_new_holder_cancels(desk: Session) -> None:
    branch_id, _ = _fetch(desk)
    s3 = desk.take_next("s1", "desk", {"fetch": branch_id})
    assert desk.cancel(branch_id, by=s3) == s3
    assert desk.branch(branch_id).report is not None


def test_cancel_by_a_non_holder_is_refused(desk: Session) -> None:
    branch_id, step_id = _fetch(desk)
    assert refusal_of(desk.cancel, branch_id, by=step_id) == Refusal.NOT_HOLDER
    assert desk.branch(branch_id).report is None


def test_a_waiting_step_wakes_when_the_handed_on_report_lands(desk: Session) -> None:
    branch_id, step_id = _fetch(desk)
    s3 = desk.take_next("s1", "desk", {"fetch": branch_id})
    desk.wait(s3, WaitFor.BRANCH)
    assert desk.step(s3).status is StepStatus.WAITING
    desk.report(step_id, {"text": "hi"})
    assert desk.step(s3).status is StepStatus.ACTIVE


def test_waiting_needs_a_held_branch(desk: Session) -> None:
    branch_id, _ = _fetch(desk)
    s3 = desk.take_next("s1", "desk")
    assert desk.branch(branch_id).report is not None
    assert refusal_of(desk.wait, s3, WaitFor.BRANCH) == Refusal.NOTHING_TO_WAIT_FOR


def test_the_state_with_holders_round_trips_through_json(desk: Session) -> None:
    branch_id, _ = _fetch(desk)
    s3 = desk.take_next("s1", "desk", {"fetch": branch_id})
    state = desk.state
    again = SessionState.model_validate_json(state.model_dump_json())
    assert again == state
    assert again.branches[branch_id].holder_id == s3


# the call view


def test_a_handed_on_calls_report_shows_in_the_holders_view(desk: Session) -> None:
    branch_id, step_id = _fetch(desk)
    holder = desk.take_next("s1", "desk", {"fetch": branch_id})
    assert desk.view(holder).calls["fetch"].status is CallStatus.PENDING
    desk.report(step_id, {"text": "ok"})
    call = desk.view(holder).calls["fetch"]
    assert (call.handle, call.status, call.fields) == (
        branch_id,
        CallStatus.DONE,
        {"text": "ok"},
    )


def test_a_condition_flips_with_the_call(desk: Session) -> None:
    _, step_id = _fetch(desk)
    assert desk.available("s1").next == ("desk",)
    desk.report(step_id, {"text": "no"})
    assert desk.available("s1").next == ("desk",)
    _, second = _fetch(desk)
    desk.report(second, {"text": "ok"})
    assert desk.available("s1").next == ("desk", "wrap")
    assert desk.take_next("s1", "wrap")


def test_the_newest_call_to_a_callee_wins(desk: Session) -> None:
    _, first = _fetch(desk)
    desk.report(first, {"text": "ok"})
    assert "wrap" in desk.available("s1").next
    second, _ = _fetch(desk)
    assert desk.view("s1").calls["fetch"].handle == second
    assert desk.view("s1").calls["fetch"].status is CallStatus.PENDING
    assert desk.available("s1").next == ("desk",)


@pytest.mark.parametrize("end", ["fail", "cancel"])
def test_a_failed_or_cancelled_call_opens_probe(desk: Session, end: str) -> None:
    assert "probe" not in desk.available("s1").spawn
    branch_id, _ = _fetch(desk)
    assert "probe" not in desk.available("s1").spawn
    if end == "fail":
        desk.fail(branch_id, "boom")
        status = CallStatus.FAILED
    else:
        desk.cancel(branch_id)
        status = CallStatus.CANCELLED
    assert desk.view("s1").calls["fetch"].status is status
    assert desk.view("s1").calls["fetch"].fields == {}
    assert "probe" in desk.available("s1").spawn
