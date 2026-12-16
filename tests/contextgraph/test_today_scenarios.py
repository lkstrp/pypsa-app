"""Walks of today's assistant through the session engine.

The tests play the code that copies report fields into scope, clears a stale verdict
and counts attempts, since the engine never writes scope on its own.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from contextgraph import (
    Engine,
    Graph,
    InMemoryStore,
    Outcome,
    Refusal,
    Session,
    WaitFor,
    load_graph,
)
from tests.support.contextgraph import refusal_of

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "contextgraph"

SETTLED = {"horizon": "2030", "region": "DE", "scenario": "base"}


@pytest.fixture(scope="module")
def today() -> Graph:
    return load_graph(FIXTURES / "today")


@pytest.fixture
def engine(today: Graph) -> Engine:
    return Engine(today, InMemoryStore())


def first_step(session: Session, branch_id: str) -> str:
    return session.branch(branch_id).step_ids[0]


def to_bundle(session: Session, scoping: str, bundle_hash: str = "b1") -> str:
    """Settle the specs at `scoping`, take `bundle` and write its hash."""
    session.write(scoping, "specs", SETTLED)
    bundle = session.take_next(scoping, "bundle")
    session.write(bundle, "bundle_hash", bundle_hash)
    return bundle


def review(session: Session, bundle: str) -> None:
    """Run a passing bundle review and copy its report into scope."""
    bundle_hash = session.state.branches["main"].scope["bundle_hash"]
    branch = session.spawn(bundle, "bundle_review", {"bundle_hash": bundle_hash})
    session.report(
        first_step(session, branch),
        {"bundle_hash": bundle_hash, "blocking_findings": 0},
    )
    report = session.step(bundle).reports[-1]
    session.write(bundle, "review_hash", report.fields["bundle_hash"])
    session.write(bundle, "review_passed", report.fields["blocking_findings"] == 0)


def submit(session: Session, bundle: str, verdict: str, run_id: str = "r1") -> None:
    """Submit, let the study run report `verdict`, and copy it into scope."""
    scope = session.state.branches["main"].scope
    attempts = scope.get("attempts", 0)
    branch = session.spawn(bundle, "study_run", {"bundle_hash": scope["bundle_hash"]})
    session.write(bundle, "attempts", attempts + 1)
    session.report(first_step(session, branch), {"run_id": run_id, "verdict": verdict})
    report = session.step(bundle).reports[-1]
    session.write(bundle, "run_id", report.fields["run_id"])
    session.write(bundle, "verdict", report.fields["verdict"])


def study(session: Session, scoping: str) -> str:
    """Walk a passing study from `scoping` to close. Return the new `chat` step."""
    bundle = to_bundle(session, scoping)
    review(session, bundle)
    submit(session, bundle, "pass")
    findings = session.take_next(bundle, "findings")
    return session.take_next(findings, "chat")


def test_topic_to_close(engine: Engine) -> None:
    session = engine.start("scoping", {"topic": "grid expansion"})
    bundle = to_bundle(session, "s1")
    assert "study_run" not in session.available(bundle).spawn

    review_branch = session.spawn(bundle, "bundle_review", {"bundle_hash": "b1"})
    assert refusal_of(session.take_next, bundle, "findings") is (
        Refusal.BLOCKED_BY_SIDE_BRANCH
    )
    session.report(
        first_step(session, review_branch),
        {"bundle_hash": "b1", "blocking_findings": 0},
    )
    session.write(bundle, "review_hash", "b1")
    session.write(bundle, "review_passed", value=True)

    run_branch = session.spawn(bundle, "study_run", {"bundle_hash": "b1"})
    session.write(bundle, "attempts", 1)
    session.wait(bundle, WaitFor.BRANCH)
    assert session.holder() == bundle

    session.report(first_step(session, run_branch), {"run_id": "r1", "verdict": "pass"})
    assert session.step(bundle).reports[-1].fields == {
        "run_id": "r1",
        "verdict": "pass",
    }
    session.write(bundle, "verdict", "pass")
    findings = session.take_next(bundle, "findings")

    assert session.available(findings).next == ("chat",)
    chat = session.take_next(findings, "chat")
    assert session.step(chat).node_id == "chat"

    # The main scope outlives the study, so the next one starts with its specs settled.
    scoping = session.take_next(chat, "scoping", {"topic": "storage"})
    assert session.available(scoping).next == ("bundle",)


def test_study_started_from_free_chat(engine: Engine) -> None:
    session = engine.start("chat")
    scoping = session.take_next("s1", "scoping", {"topic": "grid expansion"})
    step = session.step(scoping)
    assert step.received.fields == {"topic": "grid expansion"}
    assert step.thread == ()


def test_spec_dropped_after_the_bundle(engine: Engine) -> None:
    session = engine.start("scoping", {"topic": "grid expansion"})
    bundle = to_bundle(session, "s1")
    review(session, bundle)
    assert "study_run" in session.available(bundle).spawn

    session.write(bundle, "specs", {"horizon": "2030", "region": "DE"})
    available = session.available(bundle)
    assert available.next == ("scoping",)
    assert "study_run" not in available.spawn
    assert refusal_of(session.take_next, bundle, "findings") is Refusal.CONDITION_FALSE

    scoping = session.take_next(bundle, "scoping", {"topic": "grid expansion"})
    assert session.available(scoping).next == ()
    session.write(scoping, "specs", SETTLED)
    bundle = session.take_next(scoping, "bundle")
    assert "study_run" in session.available(bundle).spawn


def test_failed_run_with_a_diagnosis(engine: Engine) -> None:
    session = engine.start("chat")
    run_branch = session.spawn("s1", "adhoc_run", {"configfile": "config.yaml"})
    scoping = session.take_next("s1", "scoping", {"topic": "grid expansion"})
    chat = study(session, scoping)

    landed = session.report(
        first_step(session, run_branch), {"run_id": "r9", "status": "failed"}
    )
    assert landed == chat
    assert session.step(chat).reports[-1].fields["status"] == "failed"
    assert "diagnosis" not in session.available(chat).spawn

    session.write(chat, "run_status", "failed")
    assert "diagnosis" in session.available(chat).spawn
    diagnosis = session.spawn(chat, "diagnosis", {"run_id": "r9"})
    assert refusal_of(session.take_next, chat, "scoping", {"topic": "t"}) is (
        Refusal.BLOCKED_BY_SIDE_BRANCH
    )
    assert session.holder() == chat

    session.report(
        first_step(session, diagnosis), {"cause": "missing data", "fix": "add it"}
    )
    assert session.available(chat).next == ("scoping",)

    clone = session.spawn(chat, "workflow_clone")
    assert session.fail(clone, "the clone died") == chat
    assert session.step(chat).reports[-1].outcome is Outcome.FAILED


def test_resubmit_after_a_failed_verdict(engine: Engine) -> None:
    session = engine.start("scoping", {"topic": "grid expansion"})
    bundle = to_bundle(session, "s1")
    review(session, bundle)
    submit(session, bundle, "fail")
    findings = session.take_next(bundle, "findings")
    available = session.available(findings)
    assert available.next == ("bundle",)
    assert available.spawn == ("diagnosis",)

    bundle = session.take_next(findings, "bundle", {"prior_run_id": "r1"})
    assert session.step(bundle).received.fields == {"prior_run_id": "r1"}
    session.write(bundle, "verdict", None)
    session.write(bundle, "bundle_hash", "b2")
    assert "study_run" not in session.available(bundle).spawn

    review(session, bundle)
    submit(session, bundle, "pass", run_id="r2")
    findings = session.take_next(bundle, "findings")
    chat = session.take_next(findings, "chat")
    assert session.step(chat).node_id == "chat"


def test_the_attempt_cap(engine: Engine) -> None:
    session = engine.start("scoping", {"topic": "grid expansion"})
    bundle = to_bundle(session, "s1")
    review(session, bundle)
    submit(session, bundle, "fail")
    findings = session.take_next(bundle, "findings")
    bundle = session.take_next(findings, "bundle", {"prior_run_id": "r1"})
    session.write(bundle, "verdict", None)
    session.write(bundle, "bundle_hash", "b2")
    review(session, bundle)
    submit(session, bundle, "fail", run_id="r2")

    findings = session.take_next(bundle, "findings")
    assert session.available(findings).next == ()
    assert refusal_of(session.take_next, findings, "bundle") is (
        Refusal.CONDITION_FALSE
    )
