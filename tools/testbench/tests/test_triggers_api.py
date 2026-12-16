"""Trigger, batch and settings routes over ASGITransport with a fake Starter."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from pydantic import SecretStr

from testbench.api import create_app
from testbench.batches import BatchStore
from testbench.client import TokenTotals
from testbench.config import BenchConfig
from testbench.evals.branching import BranchNode, BranchStep
from testbench.evals.outcome import Outcome
from testbench.evals.personas import BranchAnswer
from testbench.evals.report import BatchManifest
from testbench.triggers import TriggerStore
from tests.helpers.batch_fakes import FakeStarter, VersionClient, settle

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

BODY: dict[str, Any] = {"name": "mine", "schedule": "0 4 * * *", "tier": "regression"}


class Harness:
    def __init__(
        self, http: httpx.AsyncClient, starter: FakeStarter, config: BenchConfig
    ) -> None:
        self.http = http
        self.starter = starter
        self.config = config


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    config = BenchConfig(results_dir=tmp_path, sim_model="sim-m", judge_model="judge-m")
    batches = BatchStore(Path(":memory:"))
    triggers = TriggerStore(Path(":memory:"))
    starter = FakeStarter()
    client = VersionClient({"version": "1.0+gabc", "agent_models": ["m"]})
    app = create_app(
        config,
        batches=batches,
        triggers=triggers,
        client=client,  # type: ignore[arg-type]
        starter=starter,
    )
    worker = asyncio.create_task(app.state.runner.work_forever())
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as http:
        yield Harness(http, starter, config)
    worker.cancel()
    await asyncio.gather(worker, return_exceptions=True)
    batches.close()
    triggers.close()


async def test_first_get_seeds_two_disabled_triggers(h: Harness) -> None:
    rows = (await h.http.get("/api/triggers")).json()
    assert [r["name"] for r in rows] == ["regression nightly", "capability weekly"]
    assert not any(r["enabled"] for r in rows)


async def test_crud_round_trip(h: Harness) -> None:
    created = await h.http.post("/api/triggers", json=BODY)
    assert created.status_code == 201
    tid = created.json()["id"]
    updated = await h.http.put(
        f"/api/triggers/{tid}", json={**BODY, "name": "renamed", "enabled": True}
    )
    assert updated.json()["name"] == "renamed"
    assert updated.json()["enabled"] is True
    listed = (await h.http.get("/api/triggers")).json()
    assert "renamed" in [r["name"] for r in listed]
    assert (await h.http.delete(f"/api/triggers/{tid}")).status_code == 204
    assert (await h.http.delete(f"/api/triggers/{tid}")).status_code == 404
    assert (await h.http.put(f"/api/triggers/{tid}", json=BODY)).status_code == 404


@pytest.mark.parametrize(
    "patch",
    [
        {"schedule": "not a cron"},
        {"schedule": "0 0 30 2 *"},
        {"kind": "pr"},
        {"kind": "pr", "pr_number": 0},
        {"schedule": None},
    ],
)
async def test_bad_trigger_is_422(h: Harness, patch: dict[str, Any]) -> None:
    assert (
        await h.http.post("/api/triggers", json={**BODY, **patch})
    ).status_code == 422
    made = (await h.http.post("/api/triggers", json=BODY)).json()["id"]
    put = await h.http.put(f"/api/triggers/{made}", json={**BODY, **patch})
    assert put.status_code == 422


async def test_run_now_goes_through_running_to_finished(h: Harness) -> None:
    tid = (await h.http.post("/api/triggers", json=BODY)).json()["id"]
    run = await h.http.post(f"/api/triggers/{tid}/run")
    assert run.status_code == 202
    batch = run.json()["batch"]
    await settle(lambda: h.starter.processes)
    assert "--tier" in h.starter.processes[0].argv
    rows = (await h.http.get("/api/batches", params={"trigger_id": tid})).json()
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
    listed = (await h.http.get("/api/triggers")).json()
    assert [t["last_state"] for t in listed if t["id"] == tid] == ["failed"]


async def test_two_runs_go_one_after_the_other(h: Harness) -> None:
    tid = (await h.http.post("/api/triggers", json=BODY)).json()["id"]
    await h.http.post(f"/api/triggers/{tid}/run")
    await h.http.post(f"/api/triggers/{tid}/run")
    await settle(lambda: h.starter.processes)
    await asyncio.sleep(0)
    assert len(h.starter.processes) == 1
    h.starter.processes[0].exit(0)
    await settle(lambda: len(h.starter.processes) == 2)


async def test_cancel_queued_and_running(h: Harness) -> None:
    tid = (await h.http.post("/api/triggers", json=BODY)).json()["id"]
    first = (await h.http.post(f"/api/triggers/{tid}/run")).json()["batch"]
    second = (await h.http.post(f"/api/triggers/{tid}/run")).json()["batch"]
    await settle(lambda: h.starter.processes)
    queued = await h.http.post(f"/api/batches/{second}/cancel")
    assert queued.json()["state"] == "cancelled"
    assert (await h.http.post(f"/api/batches/{second}/cancel")).status_code == 409
    assert (await h.http.post(f"/api/batches/{first}/cancel")).status_code == 200
    assert h.starter.processes[0].terminated
    assert (await h.http.post("/api/batches/nope/cancel")).status_code == 404


async def test_run_unknown_trigger_is_404(h: Harness) -> None:
    assert (await h.http.post("/api/triggers/99/run")).status_code == 404


async def test_settings_answers_the_sim_and_judge_models(h: Harness) -> None:
    got = (await h.http.get("/api/settings")).json()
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
        "prices": {"sim-m": rate, "judge-m": rate, "stale": rate},
    }
    put = await h.http.put("/api/settings", json=body)
    assert put.status_code == 200
    assert (await h.http.get("/api/settings")).json() == put.json()
    assert put.json()["k"] == 3
    assert put.json()["prices"] == {"sim-m": rate, "judge-m": rate}


PR_BODY: dict[str, Any] = {"name": "pr 12", "kind": "pr", "pr_number": 12}


async def test_pr_trigger_needs_no_schedule(h: Harness) -> None:
    created = await h.http.post("/api/triggers", json=PR_BODY)
    assert created.status_code == 201
    assert created.json()["pr_number"] == 12
    assert created.json()["schedule"] is None
    with_cron = await h.http.post(
        "/api/triggers", json={**PR_BODY, "name": "x", "schedule": "not a cron"}
    )
    assert with_cron.status_code == 201
    assert with_cron.json()["schedule"] is None


async def test_pr_access_reports_booleans_only(h: Harness) -> None:
    assert (await h.http.get("/api/pr-access")).json() == {
        "repo_url": False,
        "repo_token": False,
    }
    h.config.repo_url = "https://example.test/o/r.git"
    h.config.repo_token = SecretStr("s3cret")
    got = await h.http.get("/api/pr-access")
    assert got.json() == {"repo_url": True, "repo_token": True}
    assert "s3cret" not in got.text
    h.config.repo_token = SecretStr("")
    assert (await h.http.get("/api/pr-access")).json()["repo_token"] is False


@pytest.mark.parametrize(
    ("url", "token"),
    [(None, None), ("https://example.test/o/r.git", None), (None, "t")],
)
async def test_run_pr_trigger_without_env_is_409(
    h: Harness, url: str | None, token: str | None
) -> None:
    h.config.repo_url = url
    h.config.repo_token = None if token is None else SecretStr(token)
    tid = (await h.http.post("/api/triggers", json=PR_BODY)).json()["id"]
    run = await h.http.post(f"/api/triggers/{tid}/run")
    assert run.status_code == 409
    assert "TESTBENCH_REPO_TOKEN" in run.json()["detail"]
    assert (await h.http.get("/api/batches")).json() == []


async def test_branches_join_each_leaf_to_its_row(h: Harness) -> None:
    store: BatchStore = h.http._transport.app.state.batches  # type: ignore[attr-defined]
    store.start_batch(BatchManifest(batch="b1", started_at=datetime.now(UTC)))
    step = BranchStep(point="ask:q", answer=BranchAnswer(value="eu", id="eu"))
    store.record(
        "b1",
        Outcome.model_validate(
            {
                "name": "b1-p+eu",
                "batch": "b1",
                "kind": "study",
                "key": "p",
                "assistant_model": "m",
                "session_id": "11111111-1111-1111-1111-111111111111",
                "project_id": None,
                "status": "complete",
                "passed": True,
                "expectations": [],
                "error": None,
                "turns_used": 1,
                "wall_seconds": 1.0,
                "tokens": TokenTotals(),
                "sim_tokens": TokenTotals(),
                "branch_path": [step],
            }
        ),
        "k",
        1,
    )
    tree = BranchNode(
        point="trunk",
        answer="",
        state="leaf",
        children=[
            BranchNode(point="ask:q", answer="eu", state="leaf", name="b1-p+eu"),
            BranchNode(point="ask:q", answer="de", state="cut", reason="cut by budget"),
        ],
    )
    store.record_tree("b1", "p", 1, tree)

    body = (await h.http.get("/api/batches/b1/branches")).json()

    [entry] = body
    assert (entry["case_name"], entry["trial_index"]) == ("p", 1)
    root = entry["tree"]
    eu, de = root["children"]
    assert (eu["status"], eu["passed"]) == ("complete", True)
    assert eu["session_id"] == "11111111-1111-1111-1111-111111111111"
    assert (de["state"], de["reason"], de["status"]) == ("cut", "cut by budget", None)


async def test_branches_return_a_leaf_rows_error(h: Harness) -> None:
    store: BatchStore = h.http._transport.app.state.batches  # type: ignore[attr-defined]
    store.start_batch(BatchManifest(batch="b1", started_at=datetime.now(UTC)))
    store.record(
        "b1",
        Outcome.model_validate(
            {
                "name": "b1-p+eu",
                "batch": "b1",
                "kind": "study",
                "key": "p",
                "assistant_model": "m",
                "session_id": None,
                "project_id": None,
                "status": "infra",
                "passed": None,
                "expectations": [],
                "error": "assistant went away",
                "turns_used": 1,
                "wall_seconds": 1.0,
                "tokens": TokenTotals(),
                "sim_tokens": TokenTotals(),
            }
        ),
        "k",
        1,
    )
    tree = BranchNode(
        point="trunk",
        answer="",
        state="leaf",
        children=[
            BranchNode(point="ask:q", answer="eu", state="leaf", name="b1-p+eu"),
        ],
    )
    store.record_tree("b1", "p", 1, tree)

    [entry] = (await h.http.get("/api/batches/b1/branches")).json()

    [eu] = entry["tree"]["children"]
    assert (eu["status"], eu["error"]) == ("infra", "assistant went away")


async def test_branches_of_an_unknown_batch_is_404(h: Harness) -> None:
    assert (await h.http.get("/api/batches/nope/branches")).status_code == 404
