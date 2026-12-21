"""The job runner executes a job node's `run` and parks or fails its step."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from contextgraph import Engine, InMemoryStore, Outcome, Session, WaitFor, load_graph
from pypsa_app.backend.services.assistant.graph import chat_graph
from pypsa_app.backend.services.assistant.job_runner import JobRunner
from pypsa_app.backend.services.assistant.side_branch import FAILURE_CAP

FIXTURES = Path(__file__).parents[3] / "fixtures" / "contextgraph"
CONFIG = {"configfile": "config.yaml"}


@pytest.fixture(scope="module")
def today():
    return load_graph(FIXTURES / "today")


@pytest.fixture
def session(today) -> Session:
    return Engine(today, InMemoryStore(), lambda _id, _name: None).start("chat")


def spawned(session: Session) -> tuple[str, str]:
    branch = session.spawn("s1", "adhoc_run", CONFIG)
    return branch, session.branch(branch).step_ids[0]


def test_a_run_that_does_not_report_parks_the_step_on_an_event(
    today, session: Session
) -> None:
    _, step = spawned(session)

    JobRunner(today).run(session, step)

    assert session.step(step).wait is WaitFor.EVENT


def test_a_run_that_reports_closes_the_branch_with_the_fields(
    today, session: Session
) -> None:
    branch, step = spawned(session)
    JobRunner(today).run(session, step)
    session.deliver(step, {"wake": "fired", "run_id": "r1", "status": "ok"})

    JobRunner(today).run(session, step)

    assert session.branch(branch).report.outcome is Outcome.DONE
    assert session.view("s1").calls["adhoc_run"].fields == {
        "run_id": "r1",
        "status": "ok",
    }


def test_a_run_that_raises_fails_the_branch_with_a_capped_note(
    session: Session,
) -> None:
    branch, step = spawned(session)

    def boom(job) -> None:
        raise RuntimeError("x" * (FAILURE_CAP + 50))

    graph = SimpleNamespace(node=lambda _id: SimpleNamespace(run=boom))

    JobRunner(graph).run(session, step)

    report = session.branch(branch).report
    assert report.outcome is Outcome.FAILED
    assert report.note.startswith("RuntimeError: xxx")
    assert len(report.note) == FAILURE_CAP


@pytest.fixture
def chat() -> Session:
    return Engine(chat_graph(), InMemoryStore()).start("chat")


def test_the_watch_job_parks_until_a_wake_event_and_then_reports_it(
    chat: Session,
) -> None:
    branch = chat.spawn("s1", "watch", {"monitor_id": "m1"})
    step = chat.branch(branch).step_ids[0]
    runner = JobRunner(chat_graph())

    runner.run(chat, step)
    assert chat.step(step).wait is WaitFor.EVENT
    assert chat.branch(branch).report is None

    chat.deliver(step, {"wake": "early", "note": "run r1 finished"})
    runner.run(chat, step)

    assert chat.branch(branch).report.outcome is Outcome.DONE
    assert chat.view("s1").calls["watch"].fields == {
        "monitor_id": "m1",
        "wake": "early",
        "note": "run r1 finished",
    }
