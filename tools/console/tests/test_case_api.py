"""The case route over the console's test client."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from console.evals.branching import BranchNode
from console.evals.records import record, record_tree
from tests.test_results_api import _outcome, _queue, seed_finished

if TYPE_CHECKING:
    import httpx
    from fastapi import FastAPI

    from tests.fake_app import FakeApp

    Client = tuple[FastAPI, httpx.AsyncClient, FakeApp]

_T0 = datetime(2026, 1, 1, tzinfo=UTC)
_KEY = "merit-order"


async def test_a_case_returns_its_declared_expectations(console_app: Client) -> None:
    _, http, _ = console_app

    body = (await http.get(f"/api/cases/{_KEY}")).json()

    assert body["key"] == _KEY
    assert body["kind"] == "concept"
    assert body["tier"] == "capability"
    assert body["expect"] == {"stage": "scoping"}
    assert body["must_not"] == ["tool:load_skill:study"]
    assert body["opener"]
    assert body["history"] == []
    assert body["tree"] is None


async def test_history_spans_two_batches_newest_first(console_app: Client) -> None:
    app, http, _ = console_app
    store = app.state.batches
    seed_finished(store, "old", _T0, None, {_KEY: True})
    seed_finished(store, "new", _T0 + timedelta(days=1), None, {_KEY: False})

    body = (await http.get(f"/api/cases/{_KEY}")).json()

    assert [h["batch"] for h in body["history"]] == ["new", "old"]
    assert (body["history"][0]["passed"], body["history"][0]["counted"]) == (0, 1)


async def test_a_key_outside_the_pool_keeps_its_history(console_app: Client) -> None:
    app, http, _ = console_app
    seed_finished(app.state.batches, "old", _T0, None, {"retired": True})

    body = (await http.get("/api/cases/retired")).json()

    assert body["key"] == "retired"
    assert body["name"] is None
    assert body["kind"] is None
    assert body["tier"] is None
    assert body["opener"] is None
    assert body["expect"] == {}
    assert body["must_not"] == []
    assert [h["batch"] for h in body["history"]] == ["old"]


async def test_a_branched_case_returns_its_tree_with_leaf_outcomes(
    console_app: Client,
) -> None:
    app, http, _ = console_app
    store = app.state.batches
    _queue(store, "b1", _T0, None)
    store.set_state("b1", "running")
    leaf = f"b1-{_KEY}+eu"
    record(store, "b1", _outcome("b1", _KEY, name=leaf, passed=False), "k", 1)
    tree = BranchNode(
        point="trunk",
        answer="",
        state="leaf",
        children=[BranchNode(point="ask:q", answer="eu", state="leaf", name=leaf)],
    )
    record_tree(store, "b1", _KEY, 1, tree)

    body = (await http.get(f"/api/cases/{_KEY}")).json()

    assert body["tree"]["batch"] == "b1"
    [entry] = body["tree"]["trees"]
    [eu] = entry["tree"]["children"]
    assert (eu["status"], eu["passed"]) == ("complete", False)


async def test_an_unknown_key_is_404(console_app: Client) -> None:
    _, http, _ = console_app

    assert (await http.get("/api/cases/nope")).status_code == 404
