"""Tests for the evidence an interview saves."""

from __future__ import annotations

import json
import random
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from console.client import AppClient
from console.evals.grading import observe
from console.evals.interview import Interview
from console.evals.personas import Persona
from tests.fake_app import FakeApp, FakeTurn, chart_part, chart_ref_part
from tests.test_interview import _config, _scripted_sim

if TYPE_CHECKING:
    from pathlib import Path

    from console.evals.outcome import Outcome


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
    fake: FakeApp, turns: list[FakeTurn], tmp_path: Path
) -> tuple[Interview, Outcome, UUID]:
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
    await interview.save_evidence(tmp_path)
    return interview, outcome, session_id


def _report(fake: FakeApp, name: str, markdown: str) -> str:
    report_id = uuid4()
    fake.reports[report_id] = {"id": str(report_id), "name": name, "markdown": markdown}
    return str(report_id)


async def test_linked_reports_are_joined_in_first_seen_order(tmp_path: Path) -> None:
    fake = FakeApp()
    first, second = _report(fake, "Alpha", "a body"), _report(fake, "Beta", "b body")
    turns = [
        FakeTurn(text="t1", report_ids=[first]),
        FakeTurn(text="t2", report_ids=[second, first]),
    ]
    _, outcome, _ = await _interviewed(fake, turns, tmp_path)
    assert outcome.report_ids == [first, second]
    assert (tmp_path / "project_report.md").read_text() == (
        "## Alpha\n\na body\n\n## Beta\n\nb body\n"
    )


async def test_no_linked_report_writes_no_file_and_observes_no_report(
    tmp_path: Path,
) -> None:
    fake = FakeApp()
    _, outcome, _ = await _interviewed(fake, [FakeTurn(text="t1")], tmp_path)
    assert outcome.report_ids == []
    assert not (tmp_path / "project_report.md").exists()
    assert observe(outcome, tmp_path, None).report is False


async def test_a_chart_part_lands_as_a_figure_whose_kind_grading_reads(
    tmp_path: Path,
) -> None:
    fake = FakeApp()
    turns = [FakeTurn(text="t1", charts=[chart_part(title="Dispatch")])]
    _, outcome, _ = await _interviewed(fake, turns, tmp_path)
    figure = tmp_path / "figures" / "chart-0"
    assert json.loads((figure / "meta.json").read_text()) == {
        "kind": "dispatch",
        "title": "Dispatch",
    }
    assert json.loads((figure / "figure.json").read_text())["source"] == "dispatch"
    observed = observe(outcome, tmp_path, None)
    assert observed.chart_kinds == ["dispatch"]
    assert observed.charts == 1
    assert outcome.charts == 1


async def test_a_chart_ref_resolves_from_its_board_and_an_unknown_one_is_skipped(
    tmp_path: Path,
) -> None:
    fake = FakeApp()
    turns = [
        FakeTurn(
            text="t1",
            charts=[chart_ref_part("e1", title="Map"), chart_ref_part("gone")],
        )
    ]
    fake.set_board("network", "network.nc", [("e1", "capacity_map", "Map")])
    await _interviewed(fake, turns, tmp_path)
    meta = json.loads((tmp_path / "figures" / "e1" / "meta.json").read_text())
    assert meta == {"kind": "capacity_map", "title": "Map"}
    assert not (tmp_path / "figures" / "gone").exists()


async def test_a_study_writes_specs_and_bundle_artifacts(tmp_path: Path) -> None:
    fake = FakeApp()
    config = _config(max_turns=1)
    session_id = uuid4()
    fake.queue_session_id(session_id)
    fake.script(session_id, [FakeTurn(text="t1")])
    fake.studies[session_id] = {"stage": "pre-bundle", "specs": {"topic": "x"}}
    interview = Interview(
        _persona(),
        AppClient(config, transport=fake.transport),
        _scripted_sim(config, ["hello"]),
        config,
        batch="batch",
        rng=random.Random(0),
        until="results",
        log=lambda _msg: None,
    )
    await interview.run()
    await interview.save_evidence(tmp_path)
    assert (tmp_path / "artifacts" / "specs.yaml").read_text() == "topic: x\n"
    assert not (tmp_path / "artifacts" / "bundle.yaml").exists()
