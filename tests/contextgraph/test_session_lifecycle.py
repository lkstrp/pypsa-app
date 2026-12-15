"""Cancel, branch death, waiting, resuming and events, by what a caller can observe."""

from __future__ import annotations

import sys

import pytest

from contextgraph import (
    Outcome,
    Refusal,
    Session,
    StepStatus,
    WaitFor,
)
from tests.support.contextgraph import lookup, refusal_of, run_branch

# cancel


def test_the_user_cancels_a_branch(session: Session) -> None:
    branch_id, step_id = lookup(session, "s1")
    landed = session.cancel(branch_id)
    assert landed == "s1"
    report = session.branch(branch_id).report
    assert report is not None
    assert report.outcome is Outcome.CANCELLED
    assert report.fields == {}
    assert session.step(step_id).status is StepStatus.CLOSED
    assert session.step("s1").reports == (report,)


def test_the_spawning_step_cancels_its_branch(session: Session) -> None:
    branch_id, _ = lookup(session, "s1")
    session.cancel(branch_id, by="s1")
    assert session.branch(branch_id).report is not None


def test_another_step_cannot_cancel(session: Session) -> None:
    branch_id, step_id = lookup(session, "s1")
    assert refusal_of(session.cancel, branch_id, by=step_id) == Refusal.NOT_SPAWNER
    assert session.branch(branch_id).report is None


def test_a_closed_spawning_step_cannot_cancel(session: Session) -> None:
    branch_id, _ = lookup(session, "s1")
    session.take_next("s1", "home")
    assert refusal_of(session.cancel, branch_id, by="s1") == Refusal.STEP_CLOSED
    assert session.branch(branch_id).report is None


def test_cancel_by_an_unknown_step_raises_key_error(session: Session) -> None:
    branch_id, _ = lookup(session, "s1")
    with pytest.raises(KeyError):
        session.cancel(branch_id, by="s999")


def test_main_cannot_be_cancelled_or_failed(session: Session) -> None:
    assert refusal_of(session.cancel, "main") == Refusal.MAIN_CANNOT_END
    assert refusal_of(session.fail, "main", "n") == Refusal.MAIN_CANNOT_END


def test_an_ended_branch_cannot_be_cancelled_or_failed(session: Session) -> None:
    branch_id, _ = lookup(session, "s1")
    session.cancel(branch_id)
    assert refusal_of(session.cancel, branch_id) == Refusal.BRANCH_CLOSED
    assert refusal_of(session.fail, branch_id, "n") == Refusal.BRANCH_CLOSED


def test_cancel_cascades_through_three_levels(session: Session) -> None:
    top, top_step = lookup(session, "s1")
    mid, mid_step = lookup(session, top_step)
    leaf, leaf_step = lookup(session, mid_step)

    landed = session.cancel(top)

    assert landed == "s1"
    for branch_id in (top, mid, leaf):
        report = session.branch(branch_id).report
        assert report is not None
        assert report.outcome is Outcome.CANCELLED
    for step_id in (top_step, mid_step, leaf_step):
        assert session.step(step_id).status is StepStatus.CLOSED
    # Each cancelled report lands on its spawner's step, leaf on mid, mid on top.
    assert [r.branch_id for r in session.step(mid_step).reports] == [leaf]
    assert [r.branch_id for r in session.step(top_step).reports] == [mid]
    assert [r.branch_id for r in session.step("s1").reports] == [top]


def test_cancel_cascades_into_a_blocking_branch_with_nested_work(
    session: Session,
) -> None:
    at, branch_id, step_id = run_branch(session)
    nested, _ = lookup(session, step_id)
    landed = session.cancel(branch_id, by=at)
    assert landed == at
    assert session.branch(nested).report is not None
    assert session.step(at).reports[-1].outcome is Outcome.CANCELLED
    assert session.available(at).next == ("home",)


def test_cancel_of_a_chain_deeper_than_the_recursion_limit(session: Session) -> None:
    top, step = lookup(session, "s1")
    for _ in range(300):
        _, step = lookup(session, step)
    limit = sys.getrecursionlimit()
    sys.setrecursionlimit(250)
    try:
        session.cancel(top)
    finally:
        sys.setrecursionlimit(limit)
    assert session.branch(top).report is not None
    assert session.step(step).status is StepStatus.CLOSED


def test_cancel_leaves_other_branches_open(session: Session) -> None:
    first, _ = lookup(session, "s1")
    second, _ = lookup(session, "s1")
    session.cancel(first)
    assert session.branch(second).report is None


# fail


def test_a_dead_branch_reports_failed_to_its_spawning_step(session: Session) -> None:
    at, branch_id, step_id = run_branch(session)
    nested, _ = lookup(session, step_id)
    landed = session.fail(branch_id, "the solver crashed")
    assert landed == at
    report = session.branch(branch_id).report
    assert report is not None
    assert report.outcome is Outcome.FAILED
    assert report.note == "the solver crashed"
    assert report.fields == {}
    assert session.step(at).reports == (report,)
    assert session.step(step_id).status is StepStatus.CLOSED
    nested_report = session.branch(nested).report
    assert nested_report is not None
    assert nested_report.outcome is Outcome.CANCELLED


def test_a_dead_non_blocking_branch_reports_to_the_parents_current_step(
    session: Session,
) -> None:
    branch_id, _ = lookup(session, "s1")
    session.write("s1", "study_type", "capacity")
    moved = session.take_next("s1", "home")
    assert session.fail(branch_id, "lost") == moved


# wait, resume and events


def test_wait_on_a_branch_needs_an_open_child(session: Session) -> None:
    assert refusal_of(session.wait, "s1", WaitFor.BRANCH) == Refusal.NOTHING_TO_WAIT_FOR
    branch_id, _ = lookup(session, "s1")
    session.cancel(branch_id)
    assert refusal_of(session.wait, "s1", WaitFor.BRANCH) == Refusal.NOTHING_TO_WAIT_FOR


def test_a_waiting_step_holds_the_conversation_and_can_chat(session: Session) -> None:
    at, _, _ = run_branch(session)
    session.wait(at, WaitFor.BRANCH)
    step = session.step(at)
    assert (step.status, step.wait) == (StepStatus.WAITING, WaitFor.BRANCH)
    assert session.holder() == at
    session.append(at, "still here")
    assert session.step(at).thread == ("still here",)


def test_a_closed_or_waiting_step_cannot_wait(session: Session) -> None:
    session.wait("s1", WaitFor.USER)
    assert refusal_of(session.wait, "s1", WaitFor.USER) == Refusal.STEP_WAITING
    session.resume("s1")
    session.take_next("s1", "home")
    assert refusal_of(session.wait, "s1", WaitFor.USER) == Refusal.STEP_CLOSED


def test_a_report_wakes_a_step_waiting_on_a_branch(session: Session) -> None:
    at, branch_id, step_id = run_branch(session)
    session.wait(at, WaitFor.BRANCH)
    session.write(step_id, "result", "ok")
    summarise = session.take_next(step_id, "summarise")
    session.report(summarise, {"summary": "done"})
    step = session.step(at)
    assert (step.status, step.wait) == (StepStatus.ACTIVE, None)
    assert session.branch(branch_id).report is not None


def test_a_cancel_wakes_a_step_waiting_on_a_branch(session: Session) -> None:
    at, branch_id, _ = run_branch(session)
    session.wait(at, WaitFor.BRANCH)
    session.cancel(branch_id)
    assert session.step(at).status is StepStatus.ACTIVE


def test_resume_makes_a_waiting_step_active(session: Session) -> None:
    session.wait("s1", WaitFor.USER)
    session.resume("s1")
    step = session.step("s1")
    assert (step.status, step.wait) == (StepStatus.ACTIVE, None)


def test_resume_of_a_step_that_is_not_waiting_is_refused(session: Session) -> None:
    assert refusal_of(session.resume, "s1") == Refusal.NOT_WAITING
    session.take_next("s1", "home")
    assert refusal_of(session.resume, "s1") == Refusal.NOT_WAITING


def test_an_event_wakes_a_step_waiting_on_an_event(session: Session) -> None:
    session.wait("s1", WaitFor.EVENT)
    session.deliver("s1", {"kind": "job-finished"})
    step = session.step("s1")
    assert (step.status, step.wait) == (StepStatus.ACTIVE, None)
    assert step.events == ({"kind": "job-finished"},)


def test_a_delivery_to_a_step_not_waiting_for_an_event_is_refused(
    session: Session,
) -> None:
    assert refusal_of(session.deliver, "s1", "e") == Refusal.NOT_WAITING_FOR_EVENT
    session.wait("s1", WaitFor.USER)
    assert refusal_of(session.deliver, "s1", "e") == Refusal.NOT_WAITING_FOR_EVENT
    assert session.step("s1").events == ()
    assert session.step("s1").status is StepStatus.WAITING


# a report is held by an open blocking child


def test_report_is_refused_while_the_step_has_an_open_blocking_child(
    session: Session,
) -> None:
    _, branch_id, step_id = run_branch(session)
    session.write(step_id, "result", "ok")
    summarise = session.take_next(step_id, "summarise")
    confirm = session.spawn(summarise, "confirm")
    assert (
        refusal_of(session.report, summarise, {"summary": "s"})
        == Refusal.BLOCKED_BY_SIDE_BRANCH
    )
    session.report(session.branch(confirm).step_ids[0], {"approved": True})
    session.report(summarise, {"summary": "s"})
    assert session.branch(branch_id).report is not None
