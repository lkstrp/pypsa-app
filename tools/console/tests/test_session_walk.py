"""A session's walk through the context graph, posted as spans and read over the API."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from console.store.graphs import GraphDefinition
from tests.helpers.otlp import post_spans
from tests.helpers.span_fixtures import load_fixture

if TYPE_CHECKING:
    import httpx
    from fastapi import FastAPI

    from console.store.spans import SpanRecord
    from tests.fake_app import FakeApp

_DEFINITION = Path(__file__).parent / "fixtures" / "graph_definition.json"


def _definition() -> GraphDefinition:
    return GraphDefinition.model_validate_json(_DEFINITION.read_text())


async def _walk(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
    spans: list[SpanRecord],
    definition: GraphDefinition | None = None,
) -> dict[str, Any]:
    """Post `spans`, store `definition` and read their session's walk."""
    app, http_client, _ = console_app
    if definition is not None:
        app.state.graphs.put(definition, 1)
    await post_spans(http_client, spans)
    session_id = next(s.session_id for s in spans if s.session_id is not None)
    response = await http_client.get(f"/api/sessions/{session_id}/walk")
    assert response.status_code == 200
    return response.json()


async def _content_walk(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> dict[str, Any]:
    return await _walk(console_app, load_fixture("walk_content"), _definition())


def _steps(walk: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {step["id"]: step for step in walk["steps"]}


def _at(tick: int) -> datetime:
    """The fixture clock's reading `tick` seconds after it started."""
    return datetime.fromtimestamp(1_800_000_000 + tick, tz=UTC)


async def test_steps_are_ordered_and_say_how_they_were_entered(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    walk = await _content_walk(console_app)

    assert [
        (
            s["seq"],
            s["id"],
            s["node_id"],
            s["via"],
            s["entered_from"],
            s["entered_from_node"],
        )
        for s in walk["steps"]
    ] == [
        (1, "s1", "chat", "start", None, None),
        (2, "s2", "diagnosis", "spawn", "s1", "chat"),
        (3, "s3", "watch", "spawn", "s1", "chat"),
        (4, "s4", "study_scope", "next", "s1", "chat"),
        (5, "s5", "study_bundle", "next", "s4", "study_scope"),
        (6, "s6", "bundle_review", "spawn", "s5", "study_bundle"),
        (7, "s7", "watch", "spawn", "s5", "study_bundle"),
        (8, "s8", "chat", "next", "s5", "study_bundle"),
        (9, "s9", "study_scope", "next", "s8", "chat"),
    ]


async def test_the_loop_gives_two_chat_and_two_scope_steps_on_main(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    walk = await _content_walk(console_app)

    main = [s["node_id"] for s in walk["steps"] if s["branch_id"] == "main"]
    assert main == ["chat", "study_scope", "study_bundle", "chat", "study_scope"]
    assert walk["current_step_id"] == "s9"
    assert walk["missing"] is None


async def test_a_step_opens_and_closes_with_its_spans(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    steps = _steps(await _content_walk(console_app))

    def times(step_id: str) -> tuple[str, datetime, datetime | None]:
        step = steps[step_id]
        closed = step["closed_at"]
        return (
            step["status"],
            datetime.fromisoformat(step["opened_at"]),
            closed and datetime.fromisoformat(closed),
        )

    assert times("s1") == ("closed", _at(0), _at(7))
    # entered by `next`, so open since the chat step's last span ended
    assert times("s4") == ("closed", _at(7), _at(13))
    assert times("s3") == ("closed", _at(3), _at(11))
    assert times("s7") == ("waiting", _at(17), None)
    assert times("s9") == ("active", _at(21), None)


async def test_a_step_left_by_next_is_closed_without_its_own_last_status(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    spans = load_fixture("walk_content")
    # the turn that left the first chat step never arrived
    spans = [s for s in spans if s.start_ns != int(_at(6).timestamp()) * 10**9]

    steps = _steps(await _walk(console_app, spans))

    assert steps["s1"]["status"] == "closed"
    assert steps["s1"]["closed_at"] == steps["s4"]["opened_at"]


async def test_the_open_watch_and_the_finished_side_branches(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    walk = await _content_walk(console_app)

    assert [
        (
            b["id"],
            b["node_id"],
            b["blocking"],
            b["spawned_from"],
            b["open"],
            b["outcome"],
            b["report_to"],
        )
        for b in walk["branches"]
    ] == [
        ("main", "chat", None, None, True, None, None),
        ("b1", "diagnosis", True, "s1", False, "done", "s1"),
        # spawned by the chat step, reported while scope was open
        ("b2", "watch", False, "s1", False, "done", "s4"),
        ("b3", "bundle_review", True, "s5", False, "done", "s5"),
        ("b4", "watch", False, "s5", True, None, None),
    ]


def _message(number: int) -> str:
    return f"3e550000-0000-4000-8000-{number:012d}"


async def test_a_step_names_its_turns_and_where_its_trace_starts(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    spans = load_fixture("walk_content")

    steps = _steps(await _walk(console_app, spans))

    assert steps["s1"]["turns"] == [_message(10), _message(11)]
    assert steps["s1"]["trace"] == {
        "message_id": _message(10),
        "span_id": spans[0].span_id,
    }
    # the watch's end was exported outside any turn
    assert steps["s3"]["turns"] == [_message(10)]


async def test_content_spans_give_each_step_its_payload(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    steps = _steps(await _content_walk(console_app))

    assert steps["s4"]["payload"]["received"]["settled"] == "A Germany 2030 study."
    assert steps["s4"]["payload"]["report"] is None
    assert steps["s2"]["payload"]["report"]["cause"] == "infeasible CO2 limit"
    assert steps["s6"]["payload"]["values"] == {"bundle_hash": "bbbbbbbb"}
    assert steps["s2"]["outcome"] == "done"


async def test_metadata_spans_give_no_payload(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    walk = await _walk(console_app, load_fixture("walk_metadata"), _definition())

    assert len(walk["steps"]) == 9
    assert [s["payload"] for s in walk["steps"]] == [None] * 9


def _edges(step: dict[str, Any]) -> list[tuple[Any, ...]]:
    return [
        (e["target"], e["type"], e["state"], e["steps"], e["fact"], e["value"])
        for e in step["edges"]
    ]


async def test_edges_are_taken_open_or_closed_by_their_fact(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    walk = await _content_walk(console_app)
    steps = _steps(walk)

    assert walk["definition_hash"] == _definition().hash
    assert walk["definition_held"] is True
    assert steps["s5"]["facts"] == {"run_settled": False}
    assert _edges(steps["s5"]) == [
        ("study_results", "next", "closed", [], "run_settled", False),
        ("chat", "next", "taken", ["s8"], None, None),
        ("bundle_review", "spawn", "taken", ["s6"], None, None),
        ("watch", "spawn", "taken", ["s7"], None, None),
    ]
    assert _edges(steps["s9"]) == [
        # their conditions weigh several facts, so they name none
        ("study_change", "next", "unknown", [], None, None),
        ("study_bundle", "next", "unknown", [], None, None),
        ("chat", "next", "open", [], None, None),
        ("watch", "spawn", "open", [], None, None),
    ]
    first = steps["s5"]["edges"][0]
    assert (first["condition"], first["blocking"]) == ("run_settled", None)
    assert steps["s5"]["edges"][2]["blocking"] is True


async def test_a_declared_fact_the_app_left_out_closes_its_edge(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    spans = load_fixture("walk_content")
    for span in spans:
        span.attributes.pop("pypsa_app.fact.run_settled", None)

    steps = _steps(await _walk(console_app, spans, _definition()))

    assert _edges(steps["s5"])[0] == (
        "study_results",
        "next",
        "closed",
        [],
        "run_settled",
        None,
    )


@pytest.mark.parametrize(
    ("sent", "read"),
    [('["a","b"]', ["a", "b"]), ('{"a":1}', {"a": 1}), ("12", "12"), ("x", "x")],
)
async def test_a_fact_sent_as_json_text_is_decoded(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp], sent: str, read: object
) -> None:
    spans = load_fixture("walk_content")
    for span in spans:
        if "pypsa_app.fact.specs_ready" in span.attributes:
            span.attributes["pypsa_app.fact.specs_ready"] = sent

    steps = _steps(await _walk(console_app, spans))

    assert steps["s9"]["facts"]["specs_ready"] == read


async def test_a_condition_that_names_no_fact_is_unknown(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    definition = _definition()
    for edge in definition.edges:
        if edge.condition == "run_settled":
            edge.condition = "looks_good"

    steps = _steps(await _walk(console_app, load_fixture("walk_content"), definition))

    assert _edges(steps["s5"])[0] == (
        "study_results",
        "next",
        "unknown",
        [],
        None,
        None,
    )


async def test_without_the_stored_definition_there_are_no_edges(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    walk = await _walk(console_app, load_fixture("walk_content"))

    assert walk["definition_hash"] == _definition().hash
    assert walk["definition_held"] is False
    assert [s["edges"] for s in walk["steps"]] == [None] * 9


async def test_a_node_the_definition_does_not_know_has_no_edges(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    definition = _definition()
    definition.nodes = [n for n in definition.nodes if n.id != "chat"]

    steps = _steps(await _walk(console_app, load_fixture("walk_content"), definition))

    assert steps["s1"]["edges"] is None
    assert steps["s4"]["edges"] is not None


async def test_the_latest_turn_names_the_definition(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    spans = load_fixture("walk_content")
    # a lone node span from a newer build ends after the last turn
    spans.append(
        replace(
            spans[-1],
            name="node:watch",
            span_id="f" * 16,
            trace_id="f" * 32,
            end_ns=spans[-1].end_ns + 10**9,
            attributes=spans[-1].attributes | {"pypsa_app.graph_hash": "newer"},
        )
    )

    walk = await _walk(console_app, spans)

    assert walk["definition_hash"] == _definition().hash


async def test_an_unseen_predecessor_keeps_its_id(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    # as in a forked session, where nothing of the first chat step is here
    spans = [
        s
        for s in load_fixture("walk_content")
        if s.attributes["pypsa_app.step_id"] != "s1"
    ]

    scope = _steps(await _walk(console_app, spans))["s4"]

    assert (scope["entered_from"], scope["entered_from_node"]) == ("s1", None)
    assert datetime.fromisoformat(scope["opened_at"]) == _at(8)


async def test_a_session_from_before_the_graph_says_so(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    walk = await _walk(console_app, load_fixture("content"))

    assert walk["missing"] == "no_graph_attributes"
    assert (walk["steps"], walk["branches"]) == ([], [])
    assert walk["definition_hash"] is None
    assert walk["current_step_id"] is None


async def test_a_session_without_spans_says_so(
    console_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _, http_client, _ = console_app

    response = await http_client.get("/api/sessions/unknown/walk")

    assert response.status_code == 200
    assert response.json()["missing"] == "no_spans"
