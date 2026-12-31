"""Schedule, batch and settings routes over ASGITransport with a fake Starter."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from console.app import create_app
from console.client import TokenTotals
from console.config import ConsoleConfig
from console.evals import digest
from console.evals.branching import BranchNode, BranchStep
from console.evals.outcome import Outcome
from console.evals.personas import BranchAnswer
from console.evals.records import record, record_tree, start_batch
from console.evals.report import BatchManifest
from console.store.batches import BatchStore
from console.store.db import open_db
from console.store.schedules import ScheduleStore, Settings
from console.store.sessions import SessionStore
from console.store.spans import SpanStore
from tests.helpers.batch_fakes import FakeStarter, VersionClient, settle

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

BODY: dict[str, Any] = {"name": "mine", "schedule": "0 4 * * *", "tier": "regression"}


class Harness:
    def __init__(
        self,
        http: httpx.AsyncClient,
        starter: FakeStarter,
        config: ConsoleConfig,
        sessions: SessionStore,
    ) -> None:
        self.http = http
        self.sessions = sessions
        self.starter = starter
        self.config = config


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    config = ConsoleConfig(data_dir=tmp_path, sim_model="sim-m", judge_model="judge-m")
    db = open_db(Path(":memory:"))
    batches = BatchStore(db)
    schedules = ScheduleStore(db)
    sessions = SessionStore(db)
    starter = FakeStarter()
    client = VersionClient({"version": "1.0+gabc", "node_models": {"chat": "m"}})
    app = create_app(
        config,
        store=SpanStore(db),
        batches=batches,
        schedules=schedules,
        sessions=sessions,
        client=client,
        starter=starter,
    )
    worker = asyncio.create_task(app.state.runner.work_forever())
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as http:
        yield Harness(http, starter, config, sessions)
    worker.cancel()
    await asyncio.gather(worker, return_exceptions=True)
    db.close()


async def test_first_get_seeds_two_disabled_schedules(h: Harness) -> None:
    rows = (await h.http.get("/api/schedules")).json()
    assert [r["name"] for r in rows] == ["regression nightly", "capability weekly"]
    assert not any(r["enabled"] for r in rows)


async def test_crud_round_trip(h: Harness) -> None:
    created = await h.http.post("/api/schedules", json=BODY)
    assert created.status_code == 201
    tid = created.json()["id"]
    updated = await h.http.put(
        f"/api/schedules/{tid}", json={**BODY, "name": "renamed", "enabled": True}
    )
    assert updated.json()["name"] == "renamed"
    assert updated.json()["enabled"] is True
    listed = (await h.http.get("/api/schedules")).json()
    assert "renamed" in [r["name"] for r in listed]
    assert (await h.http.delete(f"/api/schedules/{tid}")).status_code == 204
    assert (await h.http.delete(f"/api/schedules/{tid}")).status_code == 404
    assert (await h.http.put(f"/api/schedules/{tid}", json=BODY)).status_code == 404


@pytest.mark.parametrize(
    "patch",
    [
        {"schedule": "not a cron"},
        {"schedule": "0 0 30 2 *"},
        {"schedule": None},
    ],
)
async def test_bad_schedule_is_422(h: Harness, patch: dict[str, Any]) -> None:
    assert (
        await h.http.post("/api/schedules", json={**BODY, **patch})
    ).status_code == 422
    made = (await h.http.post("/api/schedules", json=BODY)).json()["id"]
    put = await h.http.put(f"/api/schedules/{made}", json={**BODY, **patch})
    assert put.status_code == 422


async def test_run_now_goes_through_running_to_finished(h: Harness) -> None:
    tid = (await h.http.post("/api/schedules", json=BODY)).json()["id"]
    run = await h.http.post(f"/api/schedules/{tid}/run")
    assert run.status_code == 202
    batch = run.json()["batch"]
    await settle(lambda: h.starter.processes)
    assert h.starter.processes[0].batch == batch
    rows = (await h.http.get("/api/batches", params={"schedule_id": tid})).json()
    assert [r["state"] for r in rows] == ["running"]
    h.starter.processes[0].exit(3, "no stamp")
    await settle(lambda: h.starter.processes[0].tail == "no stamp")
    for _ in range(200):
        rows = (await h.http.get("/api/batches")).json()
        if rows[0]["state"] == "failed":
            break
        await asyncio.sleep(0)
    assert rows[0]["batch"] == batch
    assert (rows[0]["state"], rows[0]["stderr_tail"]) == ("failed", "no stamp")
    listed = (await h.http.get("/api/schedules")).json()
    assert [t["last_state"] for t in listed if t["id"] == tid] == ["failed"]


async def test_cancel_queued_and_running(h: Harness) -> None:
    tid = (await h.http.post("/api/schedules", json=BODY)).json()["id"]
    first = (await h.http.post(f"/api/schedules/{tid}/run")).json()["batch"]
    second = (await h.http.post(f"/api/schedules/{tid}/run")).json()["batch"]
    await settle(lambda: h.starter.processes)
    queued = await h.http.post(f"/api/batches/{second}/cancel")
    assert queued.json()["state"] == "cancelled"
    assert (await h.http.post(f"/api/batches/{second}/cancel")).status_code == 409
    assert (await h.http.post(f"/api/batches/{first}/cancel")).status_code == 200
    assert h.starter.processes[0].terminated
    assert (await h.http.post("/api/batches/nope/cancel")).status_code == 404


async def test_run_unknown_schedule_is_404(h: Harness) -> None:
    assert (await h.http.post("/api/schedules/99/run")).status_code == 404


async def test_unset_settings_answer_their_defaults_and_the_priced_models(
    h: Harness,
) -> None:
    got = (await h.http.get("/api/settings")).json()
    assert (got["k"], got["threshold"], got["retention_days"]) == (None, None, 90)
    assert got["idle_hours"] == 24
    assert got["last_aa"] is None
    assert got["prices"] == {"sim-m": None, "judge-m": None}
    assert got["price_roles"] == {"sim-m": ["sim"], "judge-m": ["judge"]}


async def test_settings_share_one_row_for_one_model(h: Harness) -> None:
    h.config.judge_model = None
    got = (await h.http.get("/api/settings")).json()
    assert got["prices"] == {"sim-m": None}
    assert got["price_roles"] == {"sim-m": ["sim", "judge"]}


async def test_settings_round_trip(h: Harness) -> None:
    rate = {"input": 1.0, "output": 2.0, "cache_read": 0.1, "cache_write": 1.5}
    body = {
        "k": 3,
        "threshold": 0.8,
        "retention_days": 30,
        "idle_hours": 6,
        "prices": {"sim-m": rate, "judge-m": rate, "stale": rate},
    }
    put = await h.http.put("/api/settings", json=body)
    assert put.status_code == 200
    assert (await h.http.get("/api/settings")).json() == put.json()
    assert put.json()["k"] == 3
    assert put.json()["retention_days"] == 30
    assert put.json()["idle_hours"] == 6
    assert put.json()["prices"] == {"sim-m": rate, "judge-m": rate}


async def test_a_write_without_retention_keeps_the_saved_choice(h: Harness) -> None:
    async def retention_after_put(body: dict[str, Any]) -> int | None:
        put = await h.http.put("/api/settings", json=body)
        assert put.status_code == 200
        got = (await h.http.get("/api/settings")).json()
        assert put.json()["retention_days"] == got["retention_days"]
        return got["retention_days"]

    assert await retention_after_put({"prices": {}}) == 90
    assert await retention_after_put({"retention_days": None, "prices": {}}) is None
    assert await retention_after_put({"prices": {}}) is None


async def test_a_settings_write_marks_every_session_record_stale(h: Harness) -> None:
    h.sessions.put_record("s1", "{}")
    assert h.sessions.record("s1") == ("{}", False)
    put = await h.http.put("/api/settings", json={"prices": {}})
    assert put.status_code == 200
    assert h.sessions.record("s1") == ("{}", True)


async def test_retention_of_zero_days_is_refused(h: Harness) -> None:
    put = await h.http.put("/api/settings", json={"retention_days": 0, "prices": {}})
    assert put.status_code == 422


def _outcome(name: str, *, batch: str = "b1", **overrides: Any) -> Outcome:
    fields: dict[str, Any] = {
        "name": name,
        "batch": batch,
        "kind": "study",
        "key": "p",
        "assistant_models": {"chat": "m"},
        "session_id": None,
        "project_id": None,
        "status": "complete",
        "passed": True,
        "error": None,
        "turns_used": 1,
        "wall_seconds": 1.0,
        "tokens": TokenTotals(),
        "sim_tokens": TokenTotals(),
    }
    return Outcome.model_validate({**fields, **overrides})


async def test_branches_join_each_leaf_to_its_row(h: Harness) -> None:
    store: BatchStore = h.http._transport.app.state.batches
    start_batch(store, BatchManifest(batch="b1", started_at=datetime.now(UTC)))
    session = "11111111-1111-1111-1111-111111111111"
    step = BranchStep(point="ask:q", answer=BranchAnswer(value="eu", id="eu"))
    ran = _outcome("b1-p+eu", session_id=session, branch_path=[step])
    broke = _outcome(
        "b1-p+uk", status="infra", passed=None, error="assistant went away"
    )
    record(store, "b1", ran, "k", 1)
    record(store, "b1", broke, "k", 1)
    tree = BranchNode(
        point="trunk",
        answer="",
        state="leaf",
        children=[
            BranchNode(point="ask:q", answer="eu", state="leaf", name="b1-p+eu"),
            BranchNode(point="ask:q", answer="uk", state="leaf", name="b1-p+uk"),
            BranchNode(point="ask:q", answer="de", state="cut", reason="cut by budget"),
        ],
    )
    record_tree(store, "b1", "p", 1, tree)

    body = (await h.http.get("/api/batches/b1/branches")).json()

    [entry] = body
    assert (entry["case_name"], entry["trial_index"]) == ("p", 1)
    root = entry["tree"]
    eu, uk, de = root["children"]
    assert (eu["status"], eu["passed"]) == ("complete", True)
    assert eu["session_id"] == session
    assert (uk["status"], uk["error"]) == ("infra", "assistant went away")
    assert (de["state"], de["reason"], de["status"]) == ("cut", "cut by budget", None)


async def test_branches_of_an_unknown_batch_is_404(h: Harness) -> None:
    assert (await h.http.get("/api/batches/nope/branches")).status_code == 404


async def test_the_digest_is_built_from_the_stored_rows(h: Harness) -> None:
    store: BatchStore = h.http._transport.app.state.batches
    start_batch(store, BatchManifest(batch="b1", started_at=datetime.now(UTC)))
    record(store, "b1", _outcome("b1-p"), "k", 1)

    resp = await h.http.get("/api/batches/b1/digest")

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/markdown")
    assert resp.text.startswith("# Digest: b1")
    assert "trials: 1" in resp.text


async def test_the_digest_judges_by_the_gate_frozen_at_batch_start(
    h: Harness,
) -> None:
    app = h.http._transport.app
    start_batch(
        app.state.batches,
        BatchManifest(batch="b1", started_at=datetime.now(UTC)),
    )
    app.state.schedules.put_settings(
        Settings(k=1, threshold=1.0), app.state.config.priced_models()
    )

    resp = await h.http.get("/api/batches/b1/digest")

    assert "gate: inert (k or threshold unset)" in resp.text


async def test_the_digest_of_an_unknown_batch_is_404(h: Harness) -> None:
    assert (await h.http.get("/api/batches/nope/digest")).status_code == 404


def _aa_outcome(index: int, *, passed: bool, batch: str = "aa") -> Outcome:
    return _outcome(f"{batch}-p-{index}", batch=batch, passed=passed)


async def test_settings_skip_a_newer_aa_batch_without_a_split(h: Harness) -> None:
    store: BatchStore = h.http._transport.app.state.batches  # type: ignore[attr-defined]
    old = datetime(2026, 1, 1, tzinfo=UTC)
    new = datetime(2026, 1, 2, tzinfo=UTC)
    start_batch(store, BatchManifest(batch="aa", started_at=old, aa=True))
    record(store, "aa", _aa_outcome(1, passed=True), "k1", 1)
    record(store, "aa", _aa_outcome(2, passed=False), "k2", 2)
    store.finish_batch("aa", old)
    start_batch(store, BatchManifest(batch="aa2", started_at=new, aa=True))
    record(store, "aa2", _aa_outcome(1, passed=True, batch="aa2"), "k1", 1)
    store.finish_batch("aa2", new)

    got = (await h.http.get("/api/settings")).json()["last_aa"]

    assert got["batch"] == "aa"
    assert (got["rate_a"], got["rate_b"], got["diff"]) == (1.0, 0.0, 1.0)


async def test_settings_reuse_the_cached_aa_split(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    store: BatchStore = h.http._transport.app.state.batches  # type: ignore[attr-defined]
    at = datetime.now(UTC)
    start_batch(store, BatchManifest(batch="aa", started_at=at, aa=True))
    record(store, "aa", _aa_outcome(1, passed=True), "k1", 1)
    record(store, "aa", _aa_outcome(2, passed=False), "k2", 2)
    store.finish_batch("aa", at)
    calls: list[int] = []
    split = digest.aa_split

    def counted(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        return split(*args, **kwargs)

    monkeypatch.setattr(digest, "aa_split", counted)

    first = (await h.http.get("/api/settings")).json()["last_aa"]
    second = (await h.http.get("/api/settings")).json()["last_aa"]
    put = (await h.http.put("/api/settings", json={"prices": {}})).json()["last_aa"]

    assert len(calls) == 1
    assert first["batch"] == "aa"
    assert first["finished_at"] is not None
    assert "interval" in first
    assert (first["rate_a"], first["rate_b"], first["diff"]) == (1.0, 0.0, 1.0)
    assert second == first
    assert put == first
