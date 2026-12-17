"""Walks of today's assistant through the session engine.

The tests play only what code still does: write `specs`, set the `bundle_hash` fact,
write the user's `submit_answer`, count attempts and unset the stale verdict and review
keys on a resubmit. The engine copies every report field that a spawn edge maps.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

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

if TYPE_CHECKING:
    from pydantic import JsonValue

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "contextgraph"

SETTLED = {"horizon": "2030", "region": "DE", "scenario": "base"}
STALE = ("verdict", "run_id", "review_hash", "review_findings", "submit_answer")


@pytest.fixture(scope="module")
def today() -> Graph:
    return load_graph(FIXTURES / "today")


@pytest.fixture
def facts() -> dict[str, JsonValue]:
    return {"bundle_hash": None, "verify_network_ready": True}


@pytest.fixture
def engine(today: Graph, facts: dict[str, JsonValue]) -> Engine:
    def provider(session_id: str, name: str) -> JsonValue:
        return facts[name]

    return Engine(today, InMemoryStore(), provider)


def first_step(session: Session, branch_id: str) -> str:
    return session.branch(branch_id).step_ids[0]


def scope(session: Session, branch_id: str) -> dict[str, object]:
    return dict(session.branch(branch_id).scope)


def start_study(session: Session, chat: str = "s1") -> tuple[str, str]:
    """Spawn a study from `chat`. Return its branch and its `scoping` step."""
    branch = session.spawn(chat, "scoping", {"topic": "grid expansion"})
    return branch, first_step(session, branch)


def to_bundle(
    session: Session,
    facts: dict[str, JsonValue],
    scoping: str,
    bundle_hash: str = "b1",
) -> str:
    """Settle the specs at `scoping`, take `bundle` and set the hash fact."""
    session.write(scoping, "specs", SETTLED)
    facts["bundle_hash"] = bundle_hash
    return session.take_next(scoping, "bundle")


def review(session: Session, facts: dict[str, JsonValue], bundle: str) -> None:
    """Run a passing bundle review and let the user answer Submit."""
    branch = session.spawn(
        bundle, "bundle_review", {"bundle_hash": facts["bundle_hash"]}
    )
    session.report(
        first_step(session, branch),
        {"bundle_hash": facts["bundle_hash"], "blocking_findings": 0},
    )
    session.write(bundle, "submit_answer", "submit")


def submit(
    session: Session, bundle: str, branch_id: str, verdict: str, run_id: str
) -> None:
    """Spawn the study run, count the attempt and let it report `verdict`."""
    attempts = scope(session, branch_id).get("attempts", 0)
    run = session.spawn(bundle, "study_run", {"bundle_hash": "any"})
    session.write(bundle, "attempts", attempts + 1)
    session.report(first_step(session, run), {"run_id": run_id, "verdict": verdict})


def resubmit(
    session: Session, facts: dict[str, JsonValue], findings: str, bundle_hash: str
) -> str:
    """Take `bundle` again and unset what the last attempt left behind."""
    bundle = session.take_next(findings, "bundle", {"prior_run_id": "r1"})
    for key in STALE:
        session.unset(bundle, key)
    facts["bundle_hash"] = bundle_hash
    return bundle


def close(session: Session, findings: str, branch_id: str) -> str:
    """Take `close` with the study's result and report it. Return the landing step."""
    study = scope(session, branch_id)
    step = session.take_next(
        findings, "close", {"verdict": study["verdict"], "run_id": study["run_id"]}
    )
    return session.report(
        step, {"verdict": study["verdict"], "run_id": study["run_id"]}
    )


def study(session: Session, facts: dict[str, JsonValue], chat: str = "s1") -> str:
    """Walk a passing study from `chat` to close. Return the step it landed on."""
    branch, scoping = start_study(session, chat)
    bundle = to_bundle(session, facts, scoping)
    review(session, facts, bundle)
    submit(session, bundle, branch, "pass", "r1")
    return close(session, session.take_next(bundle, "findings"), branch)


def test_topic_to_close(engine: Engine, facts: dict[str, JsonValue]) -> None:
    session = engine.start("chat")
    branch, scoping = start_study(session)
    assert session.holder() == scoping
    assert session.available("s1").spawn == ("scoping", "adhoc_run", "workflow_clone")

    bundle = to_bundle(session, facts, scoping)
    assert "study_run" not in session.available(bundle).spawn

    review_branch = session.spawn(bundle, "bundle_review", {"bundle_hash": "b1"})
    assert refusal_of(session.take_next, bundle, "findings") is (
        Refusal.BLOCKED_BY_SIDE_BRANCH
    )
    session.report(
        first_step(session, review_branch),
        {"bundle_hash": "b1", "blocking_findings": 0},
    )
    assert scope(session, branch)["review_hash"] == "b1"
    assert scope(session, branch)["review_findings"] == 0
    assert "study_run" not in session.available(bundle).spawn

    session.write(bundle, "submit_answer", "submit")
    run_branch = session.spawn(bundle, "study_run", {"bundle_hash": "b1"})
    session.write(bundle, "attempts", 1)
    session.wait(bundle, WaitFor.BRANCH)
    assert session.holder() == bundle

    session.report(first_step(session, run_branch), {"run_id": "r1", "verdict": "pass"})
    assert scope(session, branch)["verdict"] == "pass"
    assert scope(session, branch)["run_id"] == "r1"
    findings = session.take_next(bundle, "findings")

    assert session.available(findings).next == ("close",)
    landed = close(session, findings, branch)
    assert landed == "s1"
    assert session.holder() == "s1"
    assert scope(session, "main") == {"study_verdict": "pass", "study_run_id": "r1"}

    next_branch, _ = start_study(session)
    assert scope(session, next_branch) == {}


def test_study_started_from_free_chat(engine: Engine) -> None:
    session = engine.start("chat")
    _, scoping = start_study(session)
    step = session.step(scoping)
    assert step.received.fields == {"topic": "grid expansion"}
    assert step.thread == ()


def test_spec_dropped_after_the_bundle(
    engine: Engine, facts: dict[str, JsonValue]
) -> None:
    session = engine.start("chat")
    _, scoping = start_study(session)
    bundle = to_bundle(session, facts, scoping)
    review(session, facts, bundle)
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


def test_not_yet_keeps_submit_closed(
    engine: Engine, facts: dict[str, JsonValue]
) -> None:
    session = engine.start("chat")
    _, scoping = start_study(session)
    bundle = to_bundle(session, facts, scoping)
    review(session, facts, bundle)
    session.write(bundle, "submit_answer", "not yet")
    assert "study_run" not in session.available(bundle).spawn
    session.write(bundle, "submit_answer", "submit")
    assert "study_run" in session.available(bundle).spawn


def test_a_changed_bundle_closes_submit_and_a_ready_network_opens_close(
    engine: Engine, facts: dict[str, JsonValue]
) -> None:
    session = engine.start("chat")
    branch, scoping = start_study(session)
    bundle = to_bundle(session, facts, scoping)
    review(session, facts, bundle)
    assert "study_run" in session.available(bundle).spawn

    facts["bundle_hash"] = "b2"
    assert "study_run" not in session.available(bundle).spawn
    facts["bundle_hash"] = "b1"
    assert "study_run" in session.available(bundle).spawn

    submit(session, bundle, branch, "pass", "r1")
    findings = session.take_next(bundle, "findings")
    facts["verify_network_ready"] = False
    assert session.available(findings).next == ()
    assert refusal_of(session.take_next, findings, "close") is Refusal.CONDITION_FALSE
    facts["verify_network_ready"] = True
    assert session.available(findings).next == ("close",)


def test_failed_run_with_a_diagnosis(
    engine: Engine, facts: dict[str, JsonValue]
) -> None:
    session = engine.start("chat")
    run_branch = session.spawn("s1", "adhoc_run", {"configfile": "config.yaml"})
    chat = study(session, facts)
    assert chat == "s1"

    landed = session.report(
        first_step(session, run_branch), {"run_id": "r9", "status": "failed"}
    )
    assert landed == chat
    assert session.step(chat).reports[-1].fields["status"] == "failed"
    assert scope(session, "main")["run_status"] == "failed"
    assert "diagnosis" in session.available(chat).spawn

    diagnosis = session.spawn(chat, "diagnosis", {"run_id": "r9"})
    assert refusal_of(session.take_next, chat, "chat") is Refusal.BLOCKED_BY_SIDE_BRANCH
    assert session.holder() == chat

    session.report(
        first_step(session, diagnosis), {"cause": "missing data", "fix": "add it"}
    )
    assert session.available(chat).next == ("chat",)

    clone = session.spawn(chat, "workflow_clone")
    assert session.fail(clone, "the clone died") == chat
    assert session.step(chat).reports[-1].outcome is Outcome.FAILED
    assert "checkout" not in scope(session, "main")


def test_resubmit_after_a_failed_verdict(
    engine: Engine, facts: dict[str, JsonValue]
) -> None:
    session = engine.start("chat")
    branch, scoping = start_study(session)
    bundle = to_bundle(session, facts, scoping)
    review(session, facts, bundle)
    submit(session, bundle, branch, "fail", "r1")
    findings = session.take_next(bundle, "findings")
    available = session.available(findings)
    assert available.next == ("bundle",)
    assert available.spawn == ("diagnosis",)

    bundle = resubmit(session, facts, findings, "b2")
    assert session.step(bundle).received.fields == {"prior_run_id": "r1"}
    assert set(STALE).isdisjoint(scope(session, branch))
    assert scope(session, branch)["attempts"] == 1
    assert "study_run" not in session.available(bundle).spawn

    review(session, facts, bundle)
    submit(session, bundle, branch, "pass", "r2")
    findings = session.take_next(bundle, "findings")
    assert close(session, findings, branch) == "s1"
    assert scope(session, "main")["study_run_id"] == "r2"


def test_the_attempt_cap(engine: Engine, facts: dict[str, JsonValue]) -> None:
    session = engine.start("chat")
    branch, scoping = start_study(session)
    bundle = to_bundle(session, facts, scoping)
    review(session, facts, bundle)
    submit(session, bundle, branch, "fail", "r1")
    bundle = resubmit(session, facts, session.take_next(bundle, "findings"), "b2")
    review(session, facts, bundle)
    assert "study_run" in session.available(bundle).spawn
    submit(session, bundle, branch, "fail", "r2")

    findings = session.take_next(bundle, "findings")
    assert session.available(findings).next == ()
    assert refusal_of(session.take_next, findings, "bundle") is (
        Refusal.CONDITION_FALSE
    )


@pytest.mark.parametrize("ending", ["capped and cancelled", "closed"])
def test_two_studies_in_one_session(
    engine: Engine, facts: dict[str, JsonValue], ending: str
) -> None:
    session = engine.start("chat")
    if ending == "closed":
        study(session, facts)
    else:
        branch, scoping = start_study(session)
        bundle = to_bundle(session, facts, scoping)
        review(session, facts, bundle)
        submit(session, bundle, branch, "fail", "r1")
        bundle = resubmit(session, facts, session.take_next(bundle, "findings"), "b2")
        review(session, facts, bundle)
        submit(session, bundle, branch, "fail", "r2")
        assert session.cancel(branch) == "s1"

    second, scoping = start_study(session)
    assert scope(session, second) == {}
    bundle = to_bundle(session, facts, scoping)
    assert set(scope(session, second)) == {"specs"}
    assert "study_run" not in session.available(bundle).spawn

    review(session, facts, bundle)
    assert "study_run" in session.available(bundle).spawn
    submit(session, bundle, second, "pass", "r3")
    assert scope(session, second)["attempts"] == 1
    assert close(session, session.take_next(bundle, "findings"), second) == "s1"
    assert scope(session, "main")["study_run_id"] == "r3"


def test_leaving_a_study_halfway(engine: Engine, facts: dict[str, JsonValue]) -> None:
    session = engine.start("chat")
    branch, scoping = start_study(session)
    bundle = to_bundle(session, facts, scoping)
    review(session, facts, bundle)
    assert session.holder() == bundle

    assert session.cancel(branch) == "s1"
    assert session.holder() == "s1"
    assert session.step("s1").reports[-1].outcome is Outcome.CANCELLED
    assert "study_verdict" not in scope(session, "main")
    assert "study_run_id" not in scope(session, "main")
    assert "scoping" in session.available("s1").spawn


def test_a_clone_in_flight(
    today: Graph, engine: Engine, facts: dict[str, JsonValue]
) -> None:
    run_config = next(t for t in today.node("chat").tools if t.__name__ == "run_config")

    session = engine.start("chat")
    clone = session.spawn("s1", "workflow_clone")
    session.spawn("s1", "adhoc_run", {"configfile": "config.yaml"})
    assert run_config(scope(session, "main"), "config.yaml").startswith("refused")

    branch, scoping = start_study(session)
    bundle = to_bundle(session, facts, scoping)
    assert run_config(scope(session, "main"), "config.yaml").startswith("refused")

    landed = session.report(first_step(session, clone), {"path": "/work/flow"})
    assert landed == "s1"
    assert session.holder() == bundle
    assert scope(session, "main")["checkout"] == "/work/flow"
    assert run_config(scope(session, "main"), "config.yaml") == "running config.yaml"

    review(session, facts, bundle)
    submit(session, bundle, branch, "pass", "r1")
    assert close(session, session.take_next(bundle, "findings"), branch) == "s1"
