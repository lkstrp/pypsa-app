"""A watched job on the `today` graph: a non-blocking branch parked on an event."""

from __future__ import annotations

from pathlib import Path

import pytest

from contextgraph import (
    CallStatus,
    Engine,
    InMemoryStore,
    Outcome,
    Refusal,
    Session,
    WaitFor,
    load_graph,
)
from tests.support.contextgraph import refusal_of

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "contextgraph"
CONFIG = {"configfile": "config.yaml"}


class JobCall:
    """What a runner hands a job's `run`: the step's inputs and its way to report."""

    def __init__(self, session: Session, step_id: str) -> None:
        self._session, self._step_id = session, step_id
        step = session.step(step_id)
        self.received, self.events = step.received, step.events
        self.reported = False

    def report(self, fields: dict, note: str | None = None) -> None:
        self._session.report(self._step_id, fields, note)
        self.reported = True

    def fail(self, note: str) -> None:
        self._session.fail(self._session.step(self._step_id).branch_id, note)
        self.reported = True


@pytest.fixture(scope="module")
def today():
    return load_graph(FIXTURES / "today")


@pytest.fixture
def session(today) -> Session:
    return Engine(today, InMemoryStore(), lambda _id, _name: None).start("chat")


def run_job(today, session: Session, step_id: str) -> None:
    """Run the job as a runner would, and park it again when it did not report."""
    call = JobCall(session, step_id)
    today.node("adhoc_run").run(call)
    if not call.reported:
        session.wait(step_id, WaitFor.EVENT)


def watch(today, session: Session) -> tuple[str, str]:
    """Spawn a run from `s1`, run it once so it parks. Return branch and step ids."""
    branch = session.spawn("s1", "adhoc_run", CONFIG)
    step = session.branch(branch).step_ids[0]
    run_job(today, session, step)
    assert session.step(step).wait is WaitFor.EVENT
    return branch, step


def wake(kind: str, status: str) -> dict[str, str]:
    return {"wake": kind, "run_id": "r1", "status": status}


@pytest.mark.parametrize(("kind", "status"), [("fired", "ok"), ("expired", "timeout")])
def test_a_woken_watch_reports_to_the_step_that_holds_it_after_a_handover(
    today, session: Session, kind: str, status: str
) -> None:
    branch, step = watch(today, session)
    assert session.holder() == "s1"

    s2 = session.take_next("s1", "chat", {"run": branch})
    assert session.holder() == s2
    assert session.view(s2).calls["adhoc_run"].status is CallStatus.PENDING

    session.deliver(step, wake(kind, status))
    run_job(today, session, step)

    assert session.branch(branch).holder_id == s2
    assert session.branch(branch).report.outcome is Outcome.DONE
    call = session.view(s2).calls["adhoc_run"]
    assert call.status is CallStatus.DONE
    assert call.fields == {"run_id": "r1", "status": status}
    assert session.holder() == s2


def test_an_early_wake_reports_and_a_fresh_spawn_is_a_new_pending_call(
    today, session: Session
) -> None:
    branch, step = watch(today, session)
    session.deliver(step, wake("early", "ok"))
    run_job(today, session, step)
    assert session.view("s1").calls["adhoc_run"].fields == {
        "run_id": "r1",
        "status": "ok",
    }
    assert session.holder() == "s1"

    again = session.spawn("s1", "adhoc_run", CONFIG)
    assert again != branch
    assert session.view("s1").calls["adhoc_run"].status is CallStatus.PENDING
    assert session.holder() == "s1"


def test_a_user_cancel_lands_a_cancelled_report_on_the_holder(
    today, session: Session
) -> None:
    branch, _ = watch(today, session)
    s2 = session.take_next("s1", "chat", {"run": branch})

    assert session.cancel(branch, by=None) == s2
    assert session.branch(branch).report.outcome is Outcome.CANCELLED
    assert session.view(s2).calls["adhoc_run"].status is CallStatus.CANCELLED
    assert session.holder() == s2


def test_delivering_to_a_step_that_is_not_waiting_is_refused(
    today, session: Session
) -> None:
    branch = session.spawn("s1", "adhoc_run", CONFIG)
    step = session.branch(branch).step_ids[0]
    assert (
        refusal_of(session.deliver, step, wake("fired", "ok"))
        is Refusal.NOT_WAITING_FOR_EVENT
    )
    assert session.holder() == "s1"
    assert session.view("s1").calls["adhoc_run"].status is CallStatus.PENDING
