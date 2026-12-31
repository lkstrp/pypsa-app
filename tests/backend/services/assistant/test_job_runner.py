"""The job runner executes a job node's `run` and parks or fails its step."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from contextgraph import Engine, InMemoryStore, Outcome, Session, WaitFor
from pypsa_app.backend.services.assistant.graph import chat_graph
from pypsa_app.backend.services.assistant.job_runner import JobRunner


@pytest.fixture
def chat() -> Session:
    return Engine(chat_graph(), InMemoryStore()).start("chat")


def test_a_run_that_raises_fails_the_branch_with_a_fixed_note(
    chat: Session, caplog: pytest.LogCaptureFixture
) -> None:
    branch = chat.spawn("s1", "watch", {"monitor_id": "m1"})
    step = chat.branch(branch).step_ids[0]

    def boom(job) -> None:
        raise RuntimeError("JOB-TEXT-77ab")

    graph = SimpleNamespace(node=lambda _id: SimpleNamespace(run=boom))

    JobRunner(graph).run(chat, step)

    report = chat.branch(branch).report
    assert report.outcome is Outcome.FAILED
    assert report.note == "the job failed: internal error"
    (logged,) = [r for r in caplog.records if r.levelname == "WARNING"]
    assert logged.step_id == step
    assert "JOB-TEXT-77ab" in caplog.text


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
