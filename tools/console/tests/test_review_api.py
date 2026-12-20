"""Tests for the review queue, labels and persona draft."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import uuid4

import httpx
import yaml

from console.api import review
from console.api.review import pick_sample
from console.api.schemas import SessionRow
from console.api.session_record import Outcome, Signal
from console.evals.personas import Persona
from tests.helpers.otlp import post_spans
from tests.helpers.span_fixtures import CONTENT_ID, load_fixture, moved

if TYPE_CHECKING:
    import pytest
    from fastapi import FastAPI

    from tests.fake_app import FakeApp

    Harness = tuple[FastAPI, httpx.AsyncClient, FakeApp]

_NOW = datetime(2026, 12, 20, tzinfo=UTC)


def _row(n: int, signals: int = 0, *, eval_: bool = False) -> SessionRow:
    return SessionRow(
        id=f"s{n:03}",
        name=None,
        source="dev",
        user_hash=None,
        stage=None,
        outcome=Outcome(kind="finished", label="Finished"),
        signals=[Signal(kind="rephrase", count=signals)] if signals else [],
        turns=1,
        last_activity=_NOW,
        batch=None,
        interview=None,
        eval=eval_,
    )


def test_the_sample_is_deterministic_prefers_signals_and_caps_at_thirty() -> None:
    rows = [_row(n, signals=n % 7 if n < 40 else 0) for n in range(80)]
    rows.append(_row(900, signals=50, eval_=True))

    first = pick_sample(rows, "2026-W51")

    assert first == pick_sample(list(reversed(rows)), "2026-W51")
    assert first != pick_sample(rows, "2026-W52")
    assert len(first) == 30
    assert len({sid for sid, _ in first}) == 30
    assert "s900" not in {sid for sid, _ in first}
    by_signal = [sid for sid, by in first if by == "signal"]
    assert len(by_signal) == 20
    assert all(rows[int(sid[1:])].signals for sid in by_signal)


def test_a_small_pool_is_taken_whole() -> None:
    rows = [_row(n) for n in range(5)]

    assert sorted(sid for sid, _ in pick_sample(rows, "w")) == [r.id for r in rows]


async def _seed(http: httpx.AsyncClient) -> str:
    other = str(uuid4())
    spans = moved(load_fixture("content"), other)
    shift = int((datetime.now(UTC).timestamp() - spans[-1].end_ns / 1e9) * 1e9)
    await post_spans(http, moved(load_fixture("content"), other, shift))
    return other


async def test_the_detail_draws_the_week_sample_before_the_queue_is_read(
    console_app: Harness,
) -> None:
    _, http, _ = console_app
    session = await _seed(http)

    detail = (await http.get(f"/api/sessions/{session}")).json()

    assert detail["in_queue"] is True


async def test_the_queue_is_stored_and_labelling_raises_labelled(
    console_app: Harness,
) -> None:
    app, http, _ = console_app
    session = await _seed(http)

    queue = (await http.get("/api/review")).json()

    assert queue["total"] == 1
    assert queue["labelled"] == 0
    assert queue["items"][0]["row"]["id"] == session
    assert app.state.sessions.sample(queue["week"])
    # A later session does not change the week's stored sample.
    await _seed(http)
    assert (await http.get("/api/review")).json()["total"] == 1

    body = {
        "outcome": "finished",
        "outcome_confirmed": True,
        "failure_modes": ["wrong-tool"],
        "note": "ok",
    }
    put = await http.put(f"/api/sessions/{session}/label", json=body)
    assert put.status_code == httpx.codes.OK
    assert put.json()["failure_modes"] == ["wrong-tool"]
    after = (await http.get("/api/review")).json()
    assert after["labelled"] == 1
    assert after["items"][0]["labelled"] is True
    assert (await http.get("/api/failure-modes")).json() == ["wrong-tool"]
    detail = (await http.get(f"/api/sessions/{session}")).json()
    assert detail["in_queue"] is True


async def test_the_overview_count_drops_when_a_session_is_labelled(
    console_app: Harness,
) -> None:
    _app, http, _ = console_app
    session = await _seed(http)
    assert (await http.get("/api/overview")).json()["unlabelled_reviews"] == 1

    await http.put(
        f"/api/sessions/{session}/label",
        json={
            "outcome": "finished",
            "outcome_confirmed": False,
            "failure_modes": [],
            "note": "",
        },
    )

    assert (await http.get("/api/overview")).json()["unlabelled_reviews"] == 0


async def test_no_sample_is_pinned_while_a_batch_runs(console_app: Harness) -> None:
    # A running interview's session has no interview row yet, so it looks real.
    app, http, _ = console_app
    app.state.batches.start_batch("b1", "{}", datetime.now(UTC))
    app.state.batches.set_state("b1", "running")
    await _seed(http)

    queue = (await http.get("/api/review")).json()

    assert queue["total"] == 0
    assert not app.state.sessions.sample(queue["week"])
    app.state.batches.finish_batch("b1", datetime.now(UTC))
    assert (await http.get("/api/review")).json()["total"] == 1


async def test_an_empty_week_is_sampled_once(
    console_app: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    # With nothing to pick, later reads must not list every session again.
    _app, http, _ = console_app
    calls = []
    real = review.list_rows
    monkeypatch.setattr(
        review, "list_rows", lambda state: calls.append(1) or real(state)
    )

    assert (await http.get("/api/review")).json()["total"] == 0
    await http.get("/api/review")
    await http.get("/api/overview")

    assert len(calls) == 1


async def test_labelling_an_unknown_session_is_404(console_app: Harness) -> None:
    _app, http, _ = console_app

    response = await http.put(
        "/api/sessions/nope/label",
        json={
            "outcome": "x",
            "outcome_confirmed": True,
            "failure_modes": [],
            "note": "",
        },
    )

    assert response.status_code == httpx.codes.NOT_FOUND


async def test_the_persona_draft_is_a_valid_persona(console_app: Harness) -> None:
    _app, http, _ = console_app
    await post_spans(http, load_fixture("content"))

    response = await http.get(f"/api/sessions/{CONTENT_ID}/persona-draft")

    assert response.status_code == httpx.codes.OK
    assert response.headers["content-type"].startswith("text/yaml")
    entries = yaml.safe_load(response.text)
    assert len(entries) == 1
    persona = Persona.model_validate(entries[0])
    assert persona.kind == "study"
    assert persona.expect.stage == "results"
    assert CONTENT_ID in persona.situation
    assert persona.opener
