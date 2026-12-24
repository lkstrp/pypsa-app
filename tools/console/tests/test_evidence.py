"""Tests for the evidence an interview collects."""

from __future__ import annotations

import random
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from console.client import AppClient
from console.evals.branching import BranchStep
from console.evals.grading import observe
from console.evals.interview import Interview
from console.evals.personas import BranchAnswer, Persona
from tests.fake_app import FakeApp, FakeTurn, chart_part, chart_ref_part
from tests.test_interview import _config, _scripted_sim

if TYPE_CHECKING:
    from console.evals.outcome import Evidence, Outcome


def _persona() -> Persona:
    return Persona.model_validate(
        {
            "kind": "study",
            "topic": "capacity-expansion",
            "country": "FR",
            "situation": "You plan the grid.",
            "opener": "Hi",
            "hidden_details": ["detail one"],
        }
    )


async def _interviewed(
    fake: FakeApp, turns: list[FakeTurn]
) -> tuple[Evidence, Outcome, UUID]:
    config = _config(max_turns=len(turns))
    session_id = uuid4()
    fake.queue_session_id(session_id)
    fake.script(session_id, turns)
    interview = Interview(
        _persona(),
        AppClient(config, transport=fake.transport),
        _scripted_sim(config, ["hello"] * len(turns)),
        config,
        batch="batch",
        rng=random.Random(0),
        until="results",
        log=lambda _msg: None,
    )
    outcome = await interview.run()
    return await interview.collect_evidence(), outcome, session_id


def _report(fake: FakeApp, name: str, markdown: str) -> str:
    report_id = uuid4()
    fake.reports[report_id] = {
        "id": str(report_id),
        "name": name,
        "kind": "report",
        "body": {"markdown": markdown},
    }
    return str(report_id)


async def test_linked_reports_are_joined_in_first_seen_order() -> None:
    fake = FakeApp()
    first, second = _report(fake, "Alpha", "a body"), _report(fake, "Beta", "b body")
    turns = [
        FakeTurn(text="t1", report_ids=[first]),
        FakeTurn(text="t2", report_ids=[second, first]),
    ]
    evidence, outcome, _ = await _interviewed(fake, turns)
    assert outcome.report_ids == [first, second]
    assert evidence.report == "## Alpha\n\na body\n\n## Beta\n\nb body\n"


async def test_a_fork_keeps_the_reports_of_its_trunk() -> None:
    fake = FakeApp()
    config = _config(max_turns=1)
    trunk_project = uuid4()
    session_id = uuid4()
    fake.queue_session_id(session_id)
    report_id = _report(fake, "Alpha", "a body")
    fake.reports[UUID(report_id)]["project_id"] = str(trunk_project)
    fake.script(session_id, [FakeTurn(text="t1", report_ids=[report_id])])
    trunk = Interview(
        _persona(),
        AppClient(config, transport=fake.transport),
        _scripted_sim(config, ["hello"]),
        config,
        batch="batch",
        rng=random.Random(0),
        until="results",
        project_id=trunk_project,
        log=lambda _msg: None,
    )
    await trunk.run()

    step = BranchStep(point="closure", answer=BranchAnswer(value="explore"))
    leaf = trunk.fork(step, uuid4(), uuid4(), "leaf")

    assert (await leaf.collect_evidence()).report == "## Alpha\n\na body\n"


async def test_no_linked_report_leaves_no_report_and_observes_none() -> None:
    fake = FakeApp()
    evidence, outcome, _ = await _interviewed(fake, [FakeTurn(text="t1")])
    assert outcome.report_ids == []
    assert evidence.report is None
    assert observe(outcome, evidence, None).report is False


async def test_a_chart_part_becomes_evidence_whose_kind_grading_reads() -> None:
    fake = FakeApp()
    drawn, deleted = chart_part(title="Dispatch"), chart_part(title="Deleted")
    fake.set_chart(drawn["address"], "dispatch")
    turns = [FakeTurn(text="t1", charts=[drawn, deleted])]
    evidence, outcome, _ = await _interviewed(fake, turns)
    assert [(c.kind, c.title) for c in evidence.charts] == [("dispatch", "Dispatch")]
    observed = observe(outcome, evidence, None)
    assert observed.chart_kinds == ["dispatch"]
    assert observed.charts == 1
    assert outcome.charts == 2


async def test_a_chart_ref_resolves_from_its_board_and_an_unknown_one_is_skipped() -> (
    None
):
    fake = FakeApp()
    turns = [
        FakeTurn(
            text="t1",
            charts=[chart_ref_part("e1", title="Map"), chart_ref_part("gone")],
        )
    ]
    fake.set_board("results", "network.nc", [("e1", "capacity_map", "Map")])
    evidence, _, _ = await _interviewed(fake, turns)
    assert [(c.kind, c.title) for c in evidence.charts] == [("capacity_map", "Map")]


async def test_a_chart_ref_resolves_its_board_from_the_address_of_each_kind() -> None:
    fake = FakeApp()
    turns = [
        FakeTurn(
            text="t1",
            charts=[
                chart_ref_part("i1", scope_kind="inputs", scope_id="runs/test"),
                chart_ref_part("c1", scope_kind="compare", scope_id="run-uuid"),
            ],
        )
    ]
    fake.set_board("inputs", "runs/test", [("i1", "demand", "Demand")])
    fake.set_board("compare", "run-uuid", [("c1", "dispatch", "Dispatch")])
    evidence, _, _ = await _interviewed(fake, turns)
    assert [(c.kind, c.title) for c in evidence.charts] == [
        ("demand", "Demand"),
        ("dispatch", "Dispatch"),
    ]
