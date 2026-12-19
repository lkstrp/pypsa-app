"""Walks of today's assistant through the session engine on step-local state.

The tests play only what code still does: write `specs` and the user's `submit_answer`
on a step, set the `bundle_hash` fact, hand fields over with `next` and report what a
callee ends with. Nothing is copied between steps except by a handover or a report.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from contextgraph import (
    CallStatus,
    Engine,
    Graph,
    InMemoryStore,
    Outcome,
    Refusal,
    Session,
    StepView,
    WaitFor,
    load_graph,
)
from tests.support.contextgraph import refusal_of

if TYPE_CHECKING:
    from collections.abc import Callable

    from pydantic import JsonValue

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "contextgraph"

SETTLED = {"horizon": "2030", "region": "DE", "scenario": "base"}
TOPIC = "grid expansion"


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


@pytest.fixture
def run_config(today: Graph) -> Callable[[StepView, str], str]:
    return next(t for t in today.node("chat").tools if t.__name__ == "run_config")


def scoping_in(**given: object) -> dict[str, object]:
    """Return `scoping`'s received fields, the given ones over its defaults."""
    return {"topic": TOPIC, "specs": None, "attempts": 0, "clone": None, **given}


def bundle_in(**given: object) -> dict[str, object]:
    """Return `bundle`'s received fields, the given ones over its defaults."""
    base = {
        "topic": TOPIC,
        "specs": SETTLED,
        "attempts": 0,
        "prior_run_id": None,
        "clone": None,
    }
    return {**base, **given}


def first_step(session: Session, branch_id: str) -> str:
    return session.branch(branch_id).step_ids[0]


def start_study(session: Session, chat: str = "s1") -> tuple[str, str]:
    """Spawn a study from `chat`. Return its branch and its `scoping` step."""
    branch = session.spawn(chat, "scoping", {"topic": TOPIC})
    return branch, first_step(session, branch)


def to_bundle(
    session: Session,
    facts: dict[str, JsonValue],
    scoping: str,
    bundle_hash: str = "b1",
    clone: str | None = None,
) -> str:
    """Settle the specs at `scoping`, hand them to `bundle` and set the hash fact."""
    session.write(scoping, "specs", SETTLED)
    facts["bundle_hash"] = bundle_hash
    topic = session.view(scoping).received["topic"]
    fields: dict[str, object] = {"topic": topic, "specs": SETTLED}
    if clone is not None:
        fields["clone"] = clone
    return session.take_next(scoping, "bundle", fields)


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


def submit(session: Session, bundle: str, verdict: str, run_id: str) -> None:
    """Spawn the study run and let it report `verdict`."""
    run = session.spawn(bundle, "study_run", {"bundle_hash": "any"})
    session.report(first_step(session, run), {"run_id": run_id, "verdict": verdict})


def to_findings(session: Session, bundle: str) -> str:
    """Hand the study run's verdict and the bundle's own fields to `findings`."""
    view = session.view(bundle)
    run = view.calls["study_run"].fields
    fields: dict[str, object] = {
        "verdict": run["verdict"],
        "run_id": run["run_id"],
        "attempts": view.received.get("attempts", 0),
        "topic": view.received["topic"],
        "specs": view.received["specs"],
    }
    if view.received.get("clone") is not None:
        fields["clone"] = view.received["clone"]
    return session.take_next(bundle, "findings", fields)


def resubmit(
    session: Session, facts: dict[str, JsonValue], findings: str, bundle_hash: str
) -> str:
    """Take `bundle` again with the next attempt number and the failed run id."""
    received = session.step(findings).received.fields
    bundle = session.take_next(
        findings,
        "bundle",
        {
            "topic": received["topic"],
            "specs": received["specs"],
            "attempts": received["attempts"] + 1,  # ty: ignore[unsupported-operator]
            "prior_run_id": received["run_id"],
        },
    )
    facts["bundle_hash"] = bundle_hash
    return bundle


def close(session: Session, findings: str) -> str:
    """Take `close` with the study's result and report it. Return the landing step."""
    received = session.step(findings).received.fields
    fields = {"verdict": received["verdict"], "run_id": received["run_id"]}
    step = session.take_next(findings, "close", fields)
    return session.report(step, fields)


def study(session: Session, facts: dict[str, JsonValue], chat: str = "s1") -> str:
    """Walk a passing study from `chat` to close. Return the step it landed on."""
    _, scoping = start_study(session, chat)
    bundle = to_bundle(session, facts, scoping)
    review(session, facts, bundle)
    submit(session, bundle, "pass", "r1")
    return close(session, to_findings(session, bundle))


def fail_twice(
    session: Session, facts: dict[str, JsonValue], chat: str = "s1"
) -> tuple[str, str]:
    """Walk a study through two failed runs. Return its branch and its `findings`."""
    branch, scoping = start_study(session, chat)
    bundle = to_bundle(session, facts, scoping)
    review(session, facts, bundle)
    submit(session, bundle, "fail", "r1")
    bundle = resubmit(session, facts, to_findings(session, bundle), "b2")
    review(session, facts, bundle)
    submit(session, bundle, "fail", "r2")
    return branch, to_findings(session, bundle)


def test_topic_to_close(engine: Engine, facts: dict[str, JsonValue]) -> None:
    session = engine.start("chat")
    _, scoping = start_study(session)
    assert session.holder() == scoping
    assert session.available("s1").spawn == ("scoping", "adhoc_run", "workflow_clone")

    bundle = to_bundle(session, facts, scoping)
    assert session.view(bundle).received == bundle_in()
    assert "study_run" not in session.available(bundle).spawn

    review_branch = session.spawn(bundle, "bundle_review", {"bundle_hash": "b1"})
    assert refusal_of(session.take_next, bundle, "findings") is (
        Refusal.BLOCKED_BY_SIDE_BRANCH
    )
    session.report(
        first_step(session, review_branch),
        {"bundle_hash": "b1", "blocking_findings": 0},
    )
    review_call = session.view(bundle).calls["bundle_review"]
    assert review_call.status is CallStatus.DONE
    assert review_call.fields == {"bundle_hash": "b1", "blocking_findings": 0}
    assert "study_run" not in session.available(bundle).spawn

    session.write(bundle, "submit_answer", "submit")
    run_branch = session.spawn(bundle, "study_run", {"bundle_hash": "b1"})
    session.wait(bundle, WaitFor.BRANCH)
    assert session.holder() == bundle

    session.report(first_step(session, run_branch), {"run_id": "r1", "verdict": "pass"})
    findings = to_findings(session, bundle)
    assert session.available(findings).next == ("close",)
    assert close(session, findings) == "s1"
    assert session.holder() == "s1"

    chat_calls = session.view("s1").calls
    assert chat_calls["scoping"].status is CallStatus.DONE
    assert chat_calls["scoping"].fields == {"verdict": "pass", "run_id": "r1"}

    _, scoping = start_study(session)
    second = session.view(scoping)
    assert dict(second.received) == scoping_in()
    assert dict(second.values) == {}
    assert dict(second.calls) == {}


def test_study_started_from_free_chat(engine: Engine) -> None:
    session = engine.start("chat")
    _, scoping = start_study(session)
    step = session.step(scoping)
    assert step.received.fields == scoping_in()
    assert session.thread(scoping) == ()


def test_spec_dropped_after_the_bundle(
    engine: Engine, facts: dict[str, JsonValue]
) -> None:
    session = engine.start("chat")
    _, scoping = start_study(session)
    bundle = to_bundle(session, facts, scoping)
    review(session, facts, bundle)
    assert "study_run" in session.available(bundle).spawn

    partial = {"horizon": "2030", "region": "DE"}
    session.write(bundle, "specs", partial)
    available = session.available(bundle)
    assert available.next == ("scoping",)
    assert "study_run" not in available.spawn
    assert refusal_of(session.take_next, bundle, "findings") is Refusal.CONDITION_FALSE

    topic = session.view(bundle).received["topic"]
    scoping = session.take_next(
        bundle, "scoping", {"topic": topic, "specs": partial, "attempts": 0}
    )
    assert session.view(scoping).received == scoping_in(specs=partial)
    assert session.available(scoping).next == ()

    session.write(scoping, "specs", SETTLED)
    assert session.available(scoping).next == ("bundle",)
    bundle = session.take_next(scoping, "bundle", {"topic": topic, "specs": SETTLED})
    # The old review cannot satisfy the new step: it holds no calls.
    assert dict(session.view(bundle).calls) == {}
    assert "study_run" not in session.available(bundle).spawn
    review(session, facts, bundle)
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


def test_a_changed_bundle_hash_closes_submit_and_a_ready_network_opens_close(
    engine: Engine, facts: dict[str, JsonValue]
) -> None:
    session = engine.start("chat")
    _, scoping = start_study(session)
    bundle = to_bundle(session, facts, scoping)
    review(session, facts, bundle)
    assert "study_run" in session.available(bundle).spawn

    facts["bundle_hash"] = "b2"
    assert "study_run" not in session.available(bundle).spawn
    facts["bundle_hash"] = "b1"
    assert "study_run" in session.available(bundle).spawn

    submit(session, bundle, "pass", "r1")
    findings = to_findings(session, bundle)
    facts["verify_network_ready"] = False
    assert session.available(findings).next == ()
    assert refusal_of(session.take_next, findings, "close") is Refusal.CONDITION_FALSE
    facts["verify_network_ready"] = True
    assert session.available(findings).next == ("close",)


def test_failed_run_with_a_diagnosis(
    engine: Engine,
    facts: dict[str, JsonValue],
    run_config: Callable[[StepView, str], str],
) -> None:
    session = engine.start("chat")
    run_branch = session.spawn("s1", "adhoc_run", {"configfile": "config.yaml"})
    assert "diagnosis" not in session.available("s1").spawn
    assert study(session, facts) == "s1"

    landed = session.report(
        first_step(session, run_branch), {"run_id": "r9", "status": "failed"}
    )
    assert landed == "s1"
    assert session.step("s1").reports[-1].fields["status"] == "failed"
    assert "diagnosis" in session.available("s1").spawn

    diagnosis = session.spawn("s1", "diagnosis", {"run_id": "r9"})
    assert refusal_of(session.take_next, "s1", "chat") is (
        Refusal.BLOCKED_BY_SIDE_BRANCH
    )
    assert session.holder() == "s1"
    session.report(
        first_step(session, diagnosis), {"cause": "missing data", "fix": "add it"}
    )
    assert session.available("s1").next == ("chat",)

    clone = session.spawn("s1", "workflow_clone")
    assert session.fail(clone, "the clone died") == "s1"
    assert session.step("s1").reports[-1].outcome is Outcome.FAILED
    view = session.view("s1")
    assert view.calls["workflow_clone"].status is CallStatus.FAILED
    assert run_config(view, "config.yaml").startswith("refused")


def test_resubmit_after_a_failed_verdict(
    engine: Engine, facts: dict[str, JsonValue]
) -> None:
    session = engine.start("chat")
    _, scoping = start_study(session)
    bundle = to_bundle(session, facts, scoping)
    review(session, facts, bundle)
    submit(session, bundle, "fail", "r1")
    findings = to_findings(session, bundle)
    available = session.available(findings)
    assert available.next == ("bundle",)
    assert available.spawn == ("diagnosis",)

    bundle = resubmit(session, facts, findings, "b2")
    view = session.view(bundle)
    assert dict(view.received) == bundle_in(attempts=1, prior_run_id="r1")
    assert dict(view.values) == {}
    assert dict(view.calls) == {}
    assert "study_run" not in session.available(bundle).spawn

    review(session, facts, bundle)
    submit(session, bundle, "pass", "r2")
    assert close(session, to_findings(session, bundle)) == "s1"
    assert session.view("s1").calls["scoping"].fields == {
        "verdict": "pass",
        "run_id": "r2",
    }


def test_the_attempt_cap(engine: Engine, facts: dict[str, JsonValue]) -> None:
    session = engine.start("chat")
    branch, scoping = start_study(session)
    bundle = to_bundle(session, facts, scoping)
    review(session, facts, bundle)
    submit(session, bundle, "fail", "r1")
    bundle = resubmit(session, facts, to_findings(session, bundle), "b2")
    review(session, facts, bundle)
    assert "study_run" in session.available(bundle).spawn
    submit(session, bundle, "fail", "r2")

    findings = to_findings(session, bundle)
    assert session.available(findings).next == ()
    assert refusal_of(session.take_next, findings, "bundle") is (
        Refusal.CONDITION_FALSE
    )
    assert refusal_of(session.take_next, findings, "close") is Refusal.CONDITION_FALSE
    assert session.branch(branch).report is None


@pytest.mark.parametrize("ending", ["capped and cancelled", "closed"])
def test_two_studies_in_one_session(
    engine: Engine, facts: dict[str, JsonValue], ending: str
) -> None:
    session = engine.start("chat")
    if ending == "closed":
        study(session, facts)
    else:
        branch, _ = fail_twice(session, facts)
        assert session.cancel(branch) == "s1"

    second, scoping = start_study(session)
    assert dict(session.view(scoping).received) == scoping_in()
    assert dict(session.view(scoping).values) == {}
    bundle = to_bundle(session, facts, scoping)
    view = session.view(bundle)
    assert dict(view.received) == bundle_in()
    assert dict(view.values) == {}
    assert dict(view.calls) == {}
    assert "study_run" not in session.available(bundle).spawn

    review(session, facts, bundle)
    assert "study_run" in session.available(bundle).spawn
    submit(session, bundle, "pass", "r3")
    assert close(session, to_findings(session, bundle)) == "s1"
    assert session.branch(second).report is not None
    assert session.view("s1").calls["scoping"].fields["run_id"] == "r3"


def test_leaving_a_study_halfway(engine: Engine, facts: dict[str, JsonValue]) -> None:
    session = engine.start("chat")
    branch, scoping = start_study(session)
    clone = session.spawn(scoping, "workflow_clone")
    bundle = to_bundle(session, facts, scoping, clone=clone)
    review(session, facts, bundle)
    assert session.holder() == bundle
    assert session.branch(clone).holder_id == bundle

    assert session.cancel(branch) == "s1"
    assert session.holder() == "s1"
    assert session.step("s1").reports[-1].outcome is Outcome.CANCELLED
    view = session.view("s1")
    assert set(view.calls) == {"scoping"}
    assert view.calls["scoping"].status is CallStatus.CANCELLED
    assert dict(view.values) == {}
    assert session.branch(clone).report is not None
    assert session.branch(clone).report.outcome is Outcome.CANCELLED
    assert "scoping" in session.available("s1").spawn


def test_a_clone_in_flight(
    engine: Engine,
    facts: dict[str, JsonValue],
    run_config: Callable[[StepView, str], str],
) -> None:
    session = engine.start("chat")
    clone = session.spawn("s1", "workflow_clone")
    adhoc = session.spawn("s1", "adhoc_run", {"configfile": "config.yaml"})
    assert run_config(session.view("s1"), "config.yaml").startswith("refused")

    branch, scoping = start_study(session)
    bundle = to_bundle(session, facts, scoping)
    assert run_config(session.view("s1"), "config.yaml").startswith("refused")

    landed = session.report(first_step(session, clone), {"path": "/work/flow"})
    assert landed == "s1"
    assert session.holder() == bundle
    assert session.view("s1").calls["workflow_clone"].fields == {"path": "/work/flow"}
    assert run_config(session.view("s1"), "config.yaml") == "running config.yaml"

    review(session, facts, bundle)
    submit(session, bundle, "pass", "r1")
    assert close(session, to_findings(session, bundle)) == "s1"
    assert session.branch(branch).report is not None

    s2 = session.take_next("s1", "chat", {"run": adhoc, "clone": clone})
    assert session.branch(adhoc).holder_id == s2
    view = session.view(s2)
    assert view.calls["workflow_clone"].status is CallStatus.DONE
    assert run_config(view, "config.yaml") == "running config.yaml"
    assert view.calls["adhoc_run"].status is CallStatus.PENDING

    landed = session.report(
        first_step(session, adhoc), {"run_id": "r1", "status": "ok"}
    )
    assert landed == s2
    assert session.view(s2).calls["adhoc_run"].fields == {
        "run_id": "r1",
        "status": "ok",
    }


def test_a_chat_handover_that_omits_a_pending_handle_cancels_its_call(
    engine: Engine,
) -> None:
    session = engine.start("chat")
    clone = session.spawn("s1", "workflow_clone")
    adhoc = session.spawn("s1", "adhoc_run", {"configfile": "config.yaml"})
    s2 = session.take_next("s1", "chat", {"run": adhoc})
    assert session.branch(clone).report is not None
    assert session.branch(clone).report.outcome is Outcome.CANCELLED
    assert session.branch(adhoc).report is None
    assert session.branch(adhoc).holder_id == s2
    assert "workflow_clone" not in session.view(s2).calls


def test_the_studys_own_clone_travels_with_the_study(
    engine: Engine, facts: dict[str, JsonValue]
) -> None:
    session = engine.start("chat")
    branch, scoping = start_study(session)
    clone = session.spawn(scoping, "workflow_clone")
    assert session.branch(clone).holder_id == scoping

    bundle = to_bundle(session, facts, scoping, clone=clone)
    assert session.branch(clone).holder_id == bundle
    review(session, facts, bundle)
    submit(session, bundle, "pass", "r1")
    findings = to_findings(session, bundle)
    assert session.branch(clone).holder_id == findings

    landed = session.report(first_step(session, clone), {"path": "/work/flow"})
    assert landed == findings
    assert session.view(findings).received["clone"] == clone
    assert session.step(findings).reports[-1].fields == {"path": "/work/flow"}
    assert "workflow_clone" not in session.view("s1").calls
    assert session.branch(branch).report is None


def test_closing_a_study_cancels_its_own_pending_clone(
    engine: Engine, facts: dict[str, JsonValue]
) -> None:
    session = engine.start("chat")
    _, scoping = start_study(session)
    clone = session.spawn(scoping, "workflow_clone")
    bundle = to_bundle(session, facts, scoping, clone=clone)
    review(session, facts, bundle)
    submit(session, bundle, "pass", "r1")
    findings = to_findings(session, bundle)

    assert close(session, findings) == "s1"
    assert session.branch(clone).report is not None
    assert session.branch(clone).report.outcome is Outcome.CANCELLED
    assert "workflow_clone" not in session.view("s1").calls
