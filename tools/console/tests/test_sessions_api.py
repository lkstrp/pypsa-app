"""Tests for the session routes: list, detail and the span-derived sub-resources."""

from __future__ import annotations

import copy
import json
import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import httpx
import pytest
import yaml

from console.api.app import _app_view
from console.client import TokenTotals
from console.evals.outcome import Outcome, RunRecord, StudySnapshot
from console.evals.records import record as record_outcome
from console.store.sessions import Label
from tests.helpers.otlp import node_span, post_spans
from tests.helpers.span_fixtures import CONTENT_ID, load_fixture, moved

if TYPE_CHECKING:
    from fastapi import FastAPI

    from console.store.batches import BatchStore
    from tests.fake_app import FakeApp

REPORT_ID = "5e5510a0-0000-4000-8000-000000000002"
Harness = tuple["FastAPI", httpx.AsyncClient, "FakeApp"]


def _outcome(**overrides: Any) -> Outcome:
    defaults: dict[str, Any] = {
        "name": "batch-topic-fr",
        "batch": "batch",
        "kind": "study",
        "key": "topic",
        "topic": "topic",
        "country": "FR",
        "assistant_models": None,
        "session_id": uuid4(),
        "project_id": uuid4(),
        "status": "complete",
        "error": None,
        "turns_used": 3,
        "bundle_produced": True,
        "runs": [
            RunRecord(
                run_id=uuid4(), status="complete", verdict="pass", wall_seconds=1.5
            )
        ],
        "figures": [],
        "checks": {
            "scoping": StudySnapshot(stage="x"),
            "pre-bundle": None,
            "post-oracle": None,
        },
        "closure": "satisfied",
        "post_result_turns": 1,
        "wall_seconds": 12.3,
        "tokens": TokenTotals(input=100, output=50),
        "sim_tokens": TokenTotals(input=10, output=5),
    }
    defaults.update(overrides)
    return Outcome.model_validate(defaults)


def _write_membership(
    batches: BatchStore,
    *,
    batch: str,
    interview: str,
    session_id: Any,
    status: str = "complete",
) -> None:
    record_outcome(
        batches,
        batch,
        _outcome(batch=batch, name=interview, session_id=session_id, status=status),
        None,
        0,
    )


def _row(rows: list[dict[str, Any]], session_id: str) -> dict[str, Any]:
    return next(row for row in rows if row["id"] == session_id)


async def test_list_holds_span_only_sessions_while_the_app_session_list_fails(
    console_app: Harness,
) -> None:
    _app, http_client, _fake = console_app
    await post_spans(http_client, load_fixture("content"))

    response = await http_client.get("/api/sessions")

    assert response.status_code == httpx.codes.OK
    row = _row(response.json(), CONTENT_ID)
    assert row["name"]
    assert row["source"] == "dev"
    assert row["stage"] == "run"
    assert row["outcome"] == {"kind": "finished", "label": "finished with a run"}
    assert row["turns"] > 0
    assert row["eval"] is False
    assert {s["kind"] for s in row["signals"]} >= {"tool_error"}


async def test_list_is_sorted_by_last_activity_newest_first(
    console_app: Harness,
) -> None:
    _app, http_client, _fake = console_app
    newer = str(uuid4())
    await post_spans(http_client, load_fixture("content"))
    await post_spans(
        http_client, moved(load_fixture("content"), newer, 10_000_000_000_000)
    )

    ids = [row["id"] for row in (await http_client.get("/api/sessions")).json()]

    assert ids == [newer, CONTENT_ID]


async def test_filters_narrow_the_list(console_app: Harness) -> None:
    _app, http_client, _fake = console_app
    other = str(uuid4())
    await post_spans(http_client, load_fixture("content"))
    await post_spans(http_client, moved(load_fixture("metadata"), other))
    await post_spans(http_client, load_fixture("report"))
    both = (await http_client.get("/api/sessions")).json()
    metadata_row = _row(both, other)

    async def ids(**params: str) -> set[str]:
        response = await http_client.get("/api/sessions", params=params)
        return {row["id"] for row in response.json()}

    assert await ids(source=metadata_row["source"]) >= {other}
    assert await ids(source="dev") >= {CONTENT_ID}
    assert await ids(source="nowhere") == set()
    assert await ids(outcome="finished") >= {CONTENT_ID}
    assert CONTENT_ID not in await ids(outcome="errored")
    assert await ids(stage="run") >= {CONTENT_ID}
    assert CONTENT_ID not in await ids(stage="scoping")
    assert await ids(signal="report") == {REPORT_ID}
    assert await ids(signal="cancel") == {
        row["id"] for row in both if any(s["kind"] == "cancel" for s in row["signals"])
    }
    assert await ids(batch="nope") == set()


async def test_eval_session_shows_source_eval_and_its_verdict(
    console_app: Harness,
) -> None:
    app, http_client, _fake = console_app
    await post_spans(http_client, load_fixture("content"))
    # The session is listed and cached before the trial is recorded.
    assert (await http_client.get("/api/sessions")).status_code == httpx.codes.OK
    _write_membership(
        app.state.batches,
        batch="batch-a",
        interview="batch-a-topic-fr",
        session_id=CONTENT_ID,
    )

    rows = (await http_client.get("/api/sessions")).json()
    row = _row(rows, CONTENT_ID)

    assert row["source"] == "eval"
    assert row["eval"] is True
    assert row["batch"] == "batch-a"
    assert row["interview"] == "batch-a-topic-fr"
    assert row["outcome"]["kind"] == "eval"
    narrowed = (
        await http_client.get("/api/sessions", params={"batch": "batch-a"})
    ).json()
    assert [r["id"] for r in narrowed] == [CONTENT_ID]
    detail = (await http_client.get(f"/api/sessions/{CONTENT_ID}")).json()
    assert detail["record"]["eval"]["batch"] == "batch-a"
    assert detail["record"]["eval"]["interview"] == "batch-a-topic-fr"


async def test_detail_returns_the_record_and_can_act_follows_the_app(
    console_app: Harness,
) -> None:
    from console.api.sessions import iso_week

    app, http_client, _fake = console_app
    await post_spans(http_client, load_fixture("content"))
    app.state.sessions.put_sample(iso_week(datetime.now(UTC)), [("another", "random")])

    detail = (await http_client.get(f"/api/sessions/{CONTENT_ID}")).json()

    assert detail["record"]["session_id"] == CONTENT_ID
    assert detail["row"]["id"] == CONTENT_ID
    assert detail["can_act"] is False  # the fake app does not know this session
    assert detail["in_queue"] is False
    assert detail["label"] is None

    known = await app.state.client.create_session(uuid4(), "mine")
    await post_spans(http_client, moved(load_fixture("metadata"), known["id"]))
    mine = (await http_client.get(f"/api/sessions/{known['id']}")).json()
    assert mine["can_act"] is True


async def test_a_session_model_is_priced_from_the_settings(
    console_app: Harness,
) -> None:
    _app, http_client, _fake = console_app
    await post_spans(http_client, load_fixture("content"))
    before = (await http_client.get(f"/api/sessions/{CONTENT_ID}")).json()
    settings = (await http_client.get("/api/settings")).json()
    session_models = [
        model for model, roles in settings["price_roles"].items() if "session" in roles
    ]
    rate = {"input": 1.0, "output": 1.0, "cache_read": 1.0, "cache_write": 1.0}

    await http_client.put(
        "/api/settings",
        json={**settings, "prices": dict.fromkeys(session_models, rate)},
    )
    after = (await http_client.get(f"/api/sessions/{CONTENT_ID}")).json()

    assert session_models == ["scripted"]
    assert before["record"]["cost_eur"] is None
    assert after["record"]["cost_eur"] > 0


async def test_detail_logs_an_unreachable_app_and_hides_the_composer(
    console_app: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    app, http_client, fake = console_app
    known = await app.state.client.create_session(uuid4(), "mine")
    await post_spans(http_client, moved(load_fixture("content"), known["id"]))
    fake.unreachable = True

    with caplog.at_level(logging.WARNING, logger="console.api.app"):
        detail = (await http_client.get(f"/api/sessions/{known['id']}")).json()

    assert detail["can_act"] is False
    assert "could not reach the app" in caplog.text


async def test_detail_carries_the_label_and_queue_membership(
    console_app: Harness,
) -> None:
    from console.api.sessions import iso_week

    app, http_client, _fake = console_app
    await post_spans(http_client, load_fixture("content"))
    app.state.sessions.put_sample(iso_week(datetime.now(UTC)), [(CONTENT_ID, "random")])
    app.state.sessions.put_label(
        CONTENT_ID,
        Label(
            outcome="finished",
            outcome_confirmed=True,
            failure_modes=[],
            note="ok",
            labelled_at="2026-12-20T00:00:00Z",
        ),
    )

    detail = (await http_client.get(f"/api/sessions/{CONTENT_ID}")).json()

    assert detail["in_queue"] is True
    assert detail["label"]["note"] == "ok"


async def test_detail_of_a_new_session_without_spans_can_act(
    console_app: Harness,
) -> None:
    _app, http_client, _fake = console_app
    created = await http_client.post(
        "/api/sessions", json={"project_id": str(uuid4()), "name": "fresh"}
    )
    session_id = created.json()["id"]

    response = await http_client.get(f"/api/sessions/{session_id}")

    assert response.status_code == httpx.codes.OK
    detail = response.json()
    assert detail["can_act"] is True
    assert detail["record"]["turns"] == 0
    assert detail["record"]["name"] == "fresh"
    assert detail["row"]["stage"] is None


async def test_a_session_of_one_lone_node_span_has_no_turns_and_loads(
    console_app: Harness,
) -> None:
    _app, http_client, _fake = console_app
    session_id = str(uuid4())
    await post_spans(http_client, [node_span(session_id)])

    listed = await http_client.get("/api/sessions")
    detail = await http_client.get(f"/api/sessions/{session_id}")
    conversation = await http_client.get(f"/api/sessions/{session_id}/conversation")

    assert _row(listed.json(), session_id)["turns"] == 0
    assert detail.status_code == httpx.codes.OK
    assert detail.json()["record"]["turns"] == 0
    assert conversation.status_code == httpx.codes.OK
    assert conversation.json()["turns"] == []


async def test_detail_404s_without_spans(console_app: Harness) -> None:
    _app, http_client, _fake = console_app

    response = await http_client.get(f"/api/sessions/{uuid4()}")

    assert response.status_code == httpx.codes.NOT_FOUND


async def test_record_is_recomputed_after_a_new_span_post(console_app: Harness) -> None:
    _app, http_client, _fake = console_app
    spans = load_fixture("content")
    first_turn = spans[0].trace_id
    early = [s for s in spans if s.trace_id == first_turn]
    await post_spans(http_client, early)
    before = (await http_client.get(f"/api/sessions/{CONTENT_ID}")).json()["record"]

    await post_spans(http_client, [s for s in spans if s.trace_id != first_turn])
    after = (await http_client.get(f"/api/sessions/{CONTENT_ID}")).json()["record"]

    assert after["turns"] > before["turns"]
    assert after["last_activity"] > before["last_activity"]


async def test_artifacts_carry_the_latest_bundle_yaml(console_app: Harness) -> None:
    _app, http_client, _fake = console_app
    spans = copy.deepcopy(load_fixture("content"))
    writes = [
        s for s in spans if s.attributes.get("gen_ai.tool.name") == "write_bundle"
    ]
    writes[-1].attributes["gen_ai.tool.call.arguments"] = json.dumps(
        {"name": "de-2030", "bundle": {"solver": {"name": "highs"}}}
    )
    await post_spans(http_client, spans)

    view = (await http_client.get(f"/api/sessions/{CONTENT_ID}/artifacts")).json()

    assert yaml.safe_load(view["bundle"]) == {"solver": {"name": "highs"}}


async def test_artifacts_are_empty_without_a_bundle_call(console_app: Harness) -> None:
    _app, http_client, _fake = console_app
    await post_spans(http_client, load_fixture("metadata"))
    session_id = load_fixture("metadata")[0].session_id

    view = (await http_client.get(f"/api/sessions/{session_id}/artifacts")).json()

    assert view == {"bundle": None}


async def test_runs_list_the_submit_bundle_run_id(console_app: Harness) -> None:
    _app, http_client, _fake = console_app
    await post_spans(http_client, load_fixture("content"))

    runs = (await http_client.get(f"/api/sessions/{CONTENT_ID}/runs")).json()

    assert [r["run_id"] for r in runs] == ["7a110000-0000-4000-8000-000000000001"]
    assert runs[0]["name"] == "de-2030"
    assert isinstance(runs[0]["turn_index"], int)


async def test_toolsets_mark_each_change_after_the_first_call(
    console_app: Harness,
) -> None:
    _app, http_client, _fake = console_app
    spans = copy.deepcopy(load_fixture("content"))
    chats = [s for s in spans if s.name.startswith("chat")]
    sets = [[{"name": "a"}], [{"name": "a"}], [{"name": "b"}], [{"name": "b"}]]
    for index, chat in enumerate(chats):
        chat.attributes["gen_ai.tool.definitions"] = json.dumps(
            sets[min(index, len(sets) - 1)]
        )
    await post_spans(http_client, spans)

    uses = (await http_client.get(f"/api/sessions/{CONTENT_ID}/toolsets")).json()

    assert [u["span_id"] for u in uses] == [c.span_id for c in chats]
    assert [u["changed"] for u in uses[:4]] == [False, False, True, False]
    assert all(u["changed"] is False for u in uses[4:])
    assert uses[0]["hash"] == uses[1]["hash"] != uses[2]["hash"]
    definitions = await http_client.get(f"/api/tool-definitions/{uses[2]['hash']}")
    assert definitions.json() == [{"name": "b"}]


async def test_toolsets_compare_each_call_with_the_same_agents_call_before(
    console_app: Harness,
) -> None:
    # The subagent's calls sit between the main agent's, with a tool set of its own.
    _app, http_client, _fake = console_app
    await post_spans(http_client, load_fixture("content"))
    chats = [s for s in load_fixture("content") if s.name.startswith("chat")]
    sub = next(
        i for i, c in enumerate(chats) if c.attributes["gen_ai.agent.name"] != "agent"
    )

    uses = (await http_client.get(f"/api/sessions/{CONTENT_ID}/toolsets")).json()

    assert not any(u["changed"] for u in uses)
    assert uses[sub]["previous_hash"] is None
    assert uses[sub + 1]["previous_hash"] == uses[sub - 1]["hash"]


async def test_unknown_tool_definitions_404(console_app: Harness) -> None:
    _app, http_client, _fake = console_app

    response = await http_client.get("/api/tool-definitions/deadbeef")

    assert response.status_code == httpx.codes.NOT_FOUND


def test_runs_list_a_run_once_when_close_study_names_it_again() -> None:
    from console.api.conversation import build_conversation
    from console.api.conversation_schemas import RunRef
    from console.api.sessions import run_views

    conversation = build_conversation(CONTENT_ID, load_fixture("content"))
    (first,) = run_views(conversation)
    conversation.turns[-1].items.append(RunRef(run_id=first.run_id))

    assert run_views(conversation) == [first]


async def test_a_malformed_session_is_left_out_of_the_list_and_logged(
    console_app: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    _app, http_client, _fake = console_app
    await post_spans(http_client, load_fixture("report"))
    spans = load_fixture("content")
    chat = next(s for s in spans if s.name.startswith("chat"))
    chat.attributes["gen_ai.output.messages"] = "not json"
    await post_spans(http_client, spans)

    with caplog.at_level(logging.ERROR, logger="console.api.sessions"):
        response = await http_client.get("/api/sessions")
        review = await http_client.get("/api/review")

    assert response.status_code == httpx.codes.OK
    assert [r["id"] for r in response.json()] == [REPORT_ID]
    assert review.status_code == httpx.codes.OK
    assert CONTENT_ID in caplog.text


class _BodyNotJson:
    async def session_view(self, session_id: object) -> dict[str, Any]:
        return json.loads("<html>")


async def test_app_view_raises_on_a_body_that_is_not_json() -> None:
    # A wrong host or a proxy page must not read as "cannot act".
    with pytest.raises(json.JSONDecodeError):
        await _app_view(_BodyNotJson(), str(uuid4()))  # type: ignore[arg-type]


async def test_app_view_of_an_id_that_is_not_a_uuid_is_none() -> None:
    assert await _app_view(_BodyNotJson(), "s1") is None  # type: ignore[arg-type]
