"""The results routes: batch list, detail, trials and compare."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from console.client import TokenTotals
from console.evals.outcome import ExpectationResult, Outcome
from console.evals.records import record
from console.evals.report import BatchManifest
from console.store.batches import BatchRequest, BatchStore
from console.store.reports import FeedbackIn
from console.store.schedules import ScheduleIn, ScheduleStore

if TYPE_CHECKING:
    import httpx
    from fastapi import FastAPI

    from tests.fake_app import FakeApp

    Client = tuple[FastAPI, httpx.AsyncClient, FakeApp]

_T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _outcome(
    batch: str,
    case: str,
    *,
    passed: bool = True,
    tier: str = "regression",
    **extra: Any,
) -> Outcome:
    result = "pass" if passed else "fail"
    fields: dict[str, Any] = {
        "name": f"{batch}-{case}",
        "batch": batch,
        "kind": "study",
        "key": case,
        "tier": tier,
        "assistant_models": {"chat": "m"},
        "session_id": uuid4(),
        "project_id": uuid4(),
        "status": "complete",
        "passed": passed,
        "expectations": [
            ExpectationResult(
                name="stage", expected="results", observed="intake", result=result
            )
        ],
        "error": None,
        "turns_used": 3,
        "wall_seconds": 1.0,
        "tokens": TokenTotals(input=100, output=50),
        "sim_tokens": TokenTotals(),
    }
    fields.update(extra)
    return Outcome.model_validate(fields)


def _manifest(batch: str, at: datetime, **extra: Any) -> BatchManifest:
    fields: dict[str, Any] = {
        "batch": batch,
        "started_at": at,
        "app_commit": "abc123",
        "assistant_models": {"chat": "asst"},
        "sim_model": "sim",
        "judge_model": "judge",
    }
    return BatchManifest(**{**fields, **extra})


def _queue(
    store: BatchStore,
    batch: str,
    at: datetime,
    schedule_id: int | None,
    **extra: Any,
) -> None:
    store.enqueue(
        batch,
        BatchRequest(schedule_id=schedule_id, **extra.pop("request", {})),
        at,
        _manifest(batch, at, **extra).model_dump_json(),
    )


def seed_finished(
    store: BatchStore,
    batch: str,
    at: datetime,
    schedule_id: int | None,
    verdicts: dict[str, bool],
    **extra: Any,
) -> None:
    """A finished batch with one trial per case, passing as `verdicts` says."""
    _queue(store, batch, at, schedule_id, **extra)
    store.set_state(batch, "running")
    for case, passed in verdicts.items():
        record(store, batch, _outcome(batch, case, passed=passed), f"{case}-k", 0)
    store.finish_batch(batch, at + timedelta(minutes=5))
    store.set_state(batch, "finished")


@dataclass
class Scenario:
    first: str
    second: str
    queued: str
    schedule_id: int


async def seed_scenario(client: Client) -> Scenario:
    """Two finished batches of one schedule (A passes then fails, B the
    reverse), a queued third and one unseen report."""
    app, _, _ = client
    app.state.schedules = ScheduleStore(app.state.db)
    store: BatchStore = app.state.batches
    schedule = app.state.schedules.create(
        ScheduleIn(name="nightly", schedule="0 4 * * *", tier="regression")
    )
    seed_finished(store, "first", _T0, schedule.id, {"A": True, "B": False})
    seed_finished(
        store, "second", _T0 + timedelta(days=1), schedule.id, {"A": False, "B": True}
    )
    _queue(store, "third", _T0 + timedelta(days=2), schedule.id, planned_trials=4)
    app.state.feedback.add(
        FeedbackIn.model_validate(
            {
                "kind": "bug",
                "comment": "broke",
                "context": {
                    "service_name": "svc",
                    "mode": "server",
                    "app_version": "1",
                    "route": "/",
                    "user_agent": "ua",
                },
            }
        ),
        trusted=True,
        decoded_images=[],
    )
    return Scenario("first", "second", "third", schedule.id)


def _flips(body: dict[str, Any]) -> dict[str, str]:
    return {f["case_name"]: f["change"] for f in body["flips"]}


async def test_two_batches_of_a_schedule_flip_their_cases(console_app: Client) -> None:
    scenario = await seed_scenario(console_app)
    _, http, _ = console_app

    detail = (await http.get(f"/api/batches/{scenario.second}")).json()
    compare = (
        await http.get(
            f"/api/batches/{scenario.second}/compare",
            params={"against": scenario.first},
        )
    ).json()

    assert detail["change"]["against"] == scenario.first
    assert detail["change"]["recovered"] == 1
    assert detail["change"]["now_failing"] == 1
    assert _flips(detail) == {"A": "now_failing", "B": "recovered"}
    assert compare["flips"] == detail["flips"]
    assert (compare["base"], compare["head"]) == (scenario.first, scenario.second)

    overview = (await http.get("/api/overview")).json()
    [tier] = overview["tiers"]
    assert (tier["tier"], tier["batch"]["batch"]) == ("regression", scenario.second)
    [queued] = overview["active"]
    assert queued["batch"] == scenario.queued
    assert queued["progress"]["recorded"] == 0

    case = (await http.get("/api/cases/A")).json()
    assert [h["batch"] for h in case["history"]] == [scenario.second, scenario.first]


async def test_the_list_carries_numbers_and_the_change(console_app: Client) -> None:
    scenario = await seed_scenario(console_app)
    _, http, _ = console_app

    listed = (await http.get("/api/batches", params={"limit": 10})).json()

    by_batch = {b["batch"]: b for b in listed}
    second = by_batch[scenario.second]
    [tier] = second["numbers"]["tiers"]
    assert (tier["tier"], tier["counted"], tier["passed"]) == ("regression", 2, 1)
    assert tier["pass_rate"] == 0.5
    assert tier["interval"] is not None
    assert tier["uncounted"] == {"sim-error": 0, "infra": 0, "budget": 0}
    assert second["numbers"]["spend"]["unpriced"] == ["judge", "sim"]
    assert second["schedule_name"] == "nightly"
    assert second["app_commit"] == "abc123"
    assert second["models"] == {
        "assistant": "chat=asst",
        "sim": "sim",
        "judge": "judge",
    }
    assert second["change"]["tiers"][0]["diff"] == 0
    assert by_batch[scenario.first]["change"] is None
    assert second["progress"] is None


async def test_the_gate_is_inert_without_k(console_app: Client) -> None:
    scenario = await seed_scenario(console_app)
    _, http, _ = console_app

    detail = (await http.get(f"/api/batches/{scenario.second}")).json()

    assert detail["numbers"]["gate"]["inert"] is True


async def test_an_aa_batch_carries_the_split(console_app: Client) -> None:
    app, http, _ = console_app
    store: BatchStore = app.state.batches
    app.state.schedules = ScheduleStore(app.state.db)
    _queue(store, "aa", _T0, None, aa=True)
    store.set_state("aa", "running")
    for index in (0, 1):
        outcome = _outcome("aa", "A", name=f"aa-A-{index}")
        record(store, "aa", outcome, f"A-{index}", index)
    store.finish_batch("aa", _T0)
    store.set_state("aa", "finished")

    detail = (await http.get("/api/batches/aa")).json()

    assert detail["numbers"]["aa"] is not None


async def test_the_trials_carry_the_miss_reason_and_turns(console_app: Client) -> None:
    scenario = await seed_scenario(console_app)
    _, http, _ = console_app

    trials = (await http.get(f"/api/batches/{scenario.second}/trials")).json()

    by_case = {t["case_name"]: t for t in trials}
    miss = by_case["A"]["expectations"][0]
    assert miss["reason"] == "expected results, observed intake"
    assert by_case["B"]["expectations"][0]["reason"] is None
    assert by_case["A"]["turns"] == 3


async def test_batches_on_different_chat_models_carry_distinct_labels(
    console_app: Client,
) -> None:
    app, http, _ = console_app
    store: BatchStore = app.state.batches
    for batch, model in (("one", "m-a"), ("two", "m-b")):
        seed_finished(
            store, batch, _T0, None, {"A": True}, assistant_models={"chat": model}
        )

    labels = {
        batch: (await http.get(f"/api/batches/{batch}")).json()["models"]["assistant"]
        for batch in ("one", "two")
    }

    assert labels == {"one": "chat=m-a", "two": "chat=m-b"}


async def test_compare_with_an_unknown_batch_is_404(console_app: Client) -> None:
    scenario = await seed_scenario(console_app)
    _, http, _ = console_app

    unknown_head = await http.get(
        "/api/batches/nope/compare", params={"against": "first"}
    )
    unknown_base = await http.get(
        f"/api/batches/{scenario.second}/compare", params={"against": "nope"}
    )

    assert unknown_head.status_code == 404
    assert unknown_base.status_code == 404
    assert (await http.get("/api/batches/nope")).status_code == 404
    assert (await http.get("/api/batches/nope/trials")).status_code == 404


async def test_a_queued_and_a_running_batch_show_progress(console_app: Client) -> None:
    scenario = await seed_scenario(console_app)
    app, http, _ = console_app
    store: BatchStore = app.state.batches
    store.set_state(scenario.queued, "running")
    record(store, scenario.queued, _outcome(scenario.queued, "A"), "A-k", 0)

    detail = (await http.get(f"/api/batches/{scenario.queued}")).json()

    assert detail["progress"] == {"recorded": 1, "planned": 4}
    assert detail["numbers"] is not None


async def test_a_manual_run_shows_its_trigger(console_app: Client) -> None:
    app, http, _ = console_app
    store: BatchStore = app.state.batches
    app.state.schedules = ScheduleStore(app.state.db)
    store.enqueue(
        "m", BatchRequest(trigger="manual"), _T0, _manifest("m", _T0).model_dump_json()
    )

    detail = (await http.get("/api/batches/m")).json()

    assert detail["trigger"] == "manual"
    assert detail["numbers"] is None
    assert detail["progress"] == {"recorded": 0, "planned": None}


def test_the_numbers_cache_keys_on_state_and_row_count() -> None:
    from console.api.results_cache import ResultsCache

    cache = ResultsCache(capacity=2)
    calls: list[str] = []

    def build(tag: str) -> Any:
        calls.append(tag)
        return tag

    def rec(batch: str, state: str = "finished") -> Any:
        return type("R", (), {"batch": batch, "state": state, "finished_at": None})()

    first: Any = cache.numbers(rec("a"), [], lambda: build("a"))
    again: Any = cache.numbers(rec("a"), [], lambda: build("x"))
    assert (first, again) == ("a", "a")
    cache.numbers(rec("b"), [], lambda: build("b"))
    cache.numbers(rec("c"), [], lambda: build("c"))
    cache.numbers(rec("a"), [], lambda: build("a2"))

    assert calls == ["a", "b", "c", "a2"]

    keyed = ResultsCache()
    one: list[Any] = [object()]
    keyed.numbers(rec("d", "running"), [], lambda: build("d"))
    keyed.numbers(rec("d", "running"), [], lambda: build("d-hit"))
    keyed.numbers(rec("d", "running"), one, lambda: build("d-row"))
    keyed.numbers(rec("d", "finished"), one, lambda: build("d-done"))

    assert calls[4:] == ["d", "d-row", "d-done"]


async def test_a_repeat_listing_reloads_no_finished_batch_rows(
    console_app: Client, monkeypatch: Any
) -> None:
    await seed_scenario(console_app)
    app, http, _ = console_app
    store: BatchStore = app.state.batches
    loaded: list[str] = []
    rows = store.rows

    def counting(batch: str) -> Any:
        loaded.append(batch)
        return rows(batch)

    monkeypatch.setattr(store, "rows", counting)
    first = (await http.get("/api/batches")).json()
    loaded.clear()
    again = (await http.get("/api/batches")).json()

    assert again == first
    assert "first" not in loaded
    assert "second" not in loaded


async def test_the_batch_list_limit_is_bounded(console_app: Client) -> None:
    _, http, _ = console_app

    for limit in (-1, 0, 501):
        found = await http.get("/api/batches", params={"limit": limit})
        assert found.status_code == 422


async def test_the_gate_is_the_one_frozen_on_the_manifest(
    console_app: Client,
) -> None:
    app, http, _ = console_app
    app.state.schedules = ScheduleStore(app.state.db)
    store: BatchStore = app.state.batches
    seed_finished(
        store,
        "frozen",
        _T0,
        None,
        {"A": True, "B": False},
        gate_k=1,
        gate_threshold=1.0,
    )
    url = "/api/batches/frozen"

    before = (await http.get(url)).json()["numbers"]["gate"]
    put = await http.put(
        "/api/settings", json={"k": None, "threshold": None, "prices": {}}
    )
    after = (await http.get(url)).json()["numbers"]["gate"]

    assert put.status_code == 200
    assert before["inert"] is False
    assert before["failed"] is True
    assert after == before
