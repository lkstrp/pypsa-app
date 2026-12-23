"""The batch worker over FakeApp and a scripted sim model, from a batch row."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

import console.evals.driver as driver
import console.evals.worker as worker
from console.client import AppClient
from console.config import ConsoleConfig
from console.evals.digest import build as build_digest
from console.evals.driver import interview_name
from console.evals.gate import regression_gate
from console.evals.personas import load_personas, pick
from console.evals.pricing import ModelPrice
from console.evals.records import (
    TrialRow,
    record_to_outcome,
    stored_trees,
    trial_rows,
)
from console.evals.report import BatchManifest, CommitDrift
from console.evals.sim import SimUser
from console.evals.worker import main as worker_main
from console.evals.worker import run_batch
from console.store.batches import BatchRecord, BatchRequest, BatchStore
from console.store.db import Database, open_db
from console.store.schedules import ScheduleStore, Settings
from tests.conftest import fidelity_model
from tests.fake_app import FakeApp, FakeTurn, chart_ref_part
from tests.test_interview import _cand

if TYPE_CHECKING:
    from collections.abc import Iterator

    from pydantic_ai.messages import ModelMessage
    from pydantic_ai.models.function import AgentInfo

    from console.evals.outcome import Outcome


NOW = datetime(2026, 3, 2, 12, 0, tzinfo=UTC)


def _config() -> ConsoleConfig:
    return ConsoleConfig(
        app_url="http://test", app_user=None, app_email=None, app_password=None
    )


def _scripted_sim(config: ConsoleConfig, replies: list[str]) -> SimUser:
    """A SimUser over a FunctionModel that returns `replies` in call order."""
    it = iter(replies)

    def function(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart(content=next(it))])

    return SimUser(config, model=FunctionModel(function))


def _bundle_turn() -> FakeTurn:
    return FakeTurn(
        text="Bundle ready.",
        tool_calls=["submit_bundle"],
        run_ids=[uuid4()],
    )


# store readers


@contextmanager
def _db() -> Iterator[Database]:
    db = open_db(ConsoleConfig().db_path)
    try:
        yield db
    finally:
        db.close()


def _outcomes(batch: str) -> dict[str, Outcome]:
    """The batch's stored outcomes by interview name."""
    with _db() as db:
        return {r.interview: record_to_outcome(r) for r in BatchStore(db).rows(batch)}


def _batch_row(batch: str) -> BatchRecord:
    with _db() as db:
        row = BatchStore(db).batch_row(batch)
    assert row is not None
    return row


def _manifest(batch: str) -> BatchManifest:
    """The stored manifest, with the commit drift its batch row recorded."""
    row = _batch_row(batch)
    manifest = BatchManifest.model_validate_json(row.manifest)
    if row.commit_drift:
        manifest.commit_drift = CommitDrift.model_validate_json(row.commit_drift)
    return manifest


def _rows(batch: str = "pin") -> list[TrialRow]:
    with _db() as db:
        return trial_rows(BatchStore(db), batch)


def _statuses(rows: list[TrialRow]) -> list[str]:
    return sorted(row.status for row in rows)


def _digest(batch: str = "pin") -> str:
    with _db() as db:
        store = BatchStore(db)
        rows = trial_rows(store, batch)
        manifest = _manifest(batch)
        gate = regression_gate(rows, manifest.gate_k, manifest.gate_threshold)
        return build_digest(manifest, rows, gate, stored_trees(store, batch))


def _put_settings(settings: Settings) -> None:
    db = open_db(ConsoleConfig().db_path)
    try:
        ScheduleStore(db).put_settings(settings, ConsoleConfig().priced_models())
    finally:
        db.close()


def _put_prices(prices: dict[str, ModelPrice]) -> None:
    _put_settings(Settings(prices=prices))


def _price(rate: float) -> ModelPrice:
    return ModelPrice(input=rate, output=rate, cache_read=rate, cache_write=rate)


def _names(kind: str, n: int, tier: str | None = None) -> str:
    """The first `n` personas of `kind` as a request's `only_names`. Names, not
    keys: a key can match other personas through their shared topic."""
    chosen = pick(load_personas(), kinds=[kind], tiers=[tier] if tier else None, n=n)
    return ",".join(cand.name for cand in chosen)


def _chatty_sim(config: ConsoleConfig) -> SimUser:
    """A sim that opens with "hello" and closes with "DONE", however many
    interviews talk to it at once."""

    def function(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        heard = "Cheapest plants run first." in str(messages)
        return ModelResponse(parts=[TextPart(content="DONE" if heard else "hello")])

    return SimUser(config, model=FunctionModel(function))


def _enqueue(batch: str, config: ConsoleConfig, request: BatchRequest) -> None:
    """The row the console's runner leaves behind when it starts a batch."""
    db = open_db(config.db_path)
    try:
        store = BatchStore(db)
        store.enqueue(batch, request, NOW, "{}")
        store.set_state(batch, "running")
    finally:
        db.close()


def _run(
    batch: str,
    client: AppClient,
    sim: SimUser,
    *,
    config: ConsoleConfig | None = None,
    **request: Any,
) -> int:
    """Enqueue `batch` with `request`, mark it running and run it."""
    config = config or _config()
    _enqueue(batch, config, BatchRequest(**request))
    return run_batch(batch, config, client=client, sim=sim)


def _studies(n: int) -> tuple[FakeApp, list[UUID]]:
    """A FakeApp with `n` queued sessions that each answer with a bundle."""
    fake = FakeApp()
    ids = [uuid4() for _ in range(n)]
    for session_id in ids:
        fake.queue_session_id(session_id)
        fake.script(session_id, [_bundle_turn()])
    return fake, ids


def _run_studies(
    n: int, batch: str = "pin", *, fake: FakeApp | None = None, **request: Any
) -> int:
    """Run the first `n` study personas, one bundle turn each."""
    fake = fake or _studies(n)[0]
    config = _config()
    return _run(
        batch,
        AppClient(config, transport=fake.transport),
        _scripted_sim(config, ["hello"] * n),
        kinds="study",
        only_names=_names("study", n),
        **request,
    )


# a batch row


def test_a_batch_that_is_not_running_is_refused(
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = _config()
    db = open_db(config.db_path)
    try:
        BatchStore(db).enqueue("q1", BatchRequest(kinds="concept"), NOW, "{}")
    finally:
        db.close()

    code = run_batch(
        "q1", config, client=AppClient(config, transport=FakeApp().transport)
    )

    assert code == 2
    assert "is queued, not running" in capsys.readouterr().err
    assert _outcomes("q1") == {}


def test_an_unknown_batch_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    code = run_batch("nope", _config())

    assert code == 2
    assert "no batch 'nope'" in capsys.readouterr().err


def test_the_worker_takes_exactly_one_batch_id(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert worker_main([]) == 2
    assert worker_main(["a", "b"]) == 2
    assert "usage: python -m console.evals.worker <batch>" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("variable", "value", "setting"),
    [
        pytest.param(
            "CONSOLE_APP_PASSWORD",
            "example-password-not-a-secret",
            "app_password",
            id="partial-credentials",
        ),
        pytest.param("CONSOLE_PORT", "bogus-port-value", "port", id="port"),
        pytest.param(
            "CONSOLE_NODE_MODELS", "bogus-node-value", "node_models", id="node-models"
        ),
    ],
)
def test_an_invalid_setting_exits_2_and_prints_no_supplied_value(
    variable: str,
    value: str,
    setting: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    token = "example-token-not-a-secret"
    monkeypatch.setenv("CONSOLE_RECEIVER_TOKEN", token)
    monkeypatch.setenv(variable, value)

    code = worker_main(["1"])

    assert code == 2
    err = capsys.readouterr().err
    assert "config error" in err
    assert setting in err
    # Pydantic shortens the input in the middle, so a leak shows only its ends.
    for supplied in (token, value):
        assert supplied[:7] not in err
        assert supplied[-7:] not in err


def test_an_unknown_only_name_is_a_config_error() -> None:
    config = _config()
    code = _run(
        "bad",
        AppClient(config, transport=FakeApp().transport),
        _scripted_sim(config, []),
        only_names="not-a-real-candidate-key",
    )

    assert code == 2


def test_an_unknown_tier_is_a_config_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = _config()
    code = _run(
        "bad",
        AppClient(config, transport=FakeApp().transport),
        _scripted_sim(config, []),
        tier="flaky",
    )

    assert code == 2
    assert "tier 'flaky'" in capsys.readouterr().err


# study kinds


def test_a_study_run_records_the_outcome_and_finishes_the_row() -> None:
    fake, [session_id] = _studies(1)
    config = _config()

    rc = _run(
        "b1",
        AppClient(config, transport=fake.transport),
        _scripted_sim(config, ["Please help me plan a study."]),
        kinds="study",
        only_names=_names("study", 1),
    )

    assert rc == 0
    cand = pick(load_personas(), kinds=["study"], n=1)[0]
    name = interview_name("b1", cand)
    assert [(r.interview, r.status) for r in _rows("b1")] == [(name, "complete")]
    outcome = _outcomes("b1")[name]
    assert outcome.status == "complete"
    assert outcome.batch == "b1"
    assert outcome.session_id == session_id
    assert outcome.bundle_produced is True
    row = _batch_row("b1")
    assert row.finished_at is not None
    assert row.state == "finished"


def test_a_fidelity_hit_lands_as_sim_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        driver, "FIDELITY_MODEL", fidelity_model(("quit_early", "contradicted"))
    )
    fake, _ = _studies(1)
    config = _config()

    rc = _run(
        "b1",
        AppClient(config, transport=fake.transport),
        _scripted_sim(config, ["Please help me plan a study."]),
        kinds="study",
        only_names=_names("study", 1),
    )

    assert rc == 0  # capability tier does not gate
    cand = pick(load_personas(), kinds=["study"], n=1)[0]
    outcome = _outcomes("b1")[interview_name("b1", cand)]
    assert outcome.status == "sim-error"
    assert outcome.error == "sim fidelity: quit_early, contradicted"
    with _db() as db:
        [row] = trial_rows(BatchStore(db), "b1")
    assert row.judges["fidelity"]["quit_early"]["verdict"] == "yes"
    assert (row.tier, row.status) == ("capability", "sim-error")


def test_a_budget_skipped_interview_is_not_fidelity_judged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    judged: list[object] = []

    async def record(*args: object, **_kwargs: object) -> None:
        judged.append(args)

    monkeypatch.setattr(driver, "_judge_fidelity", record)
    monkeypatch.setattr(driver.Budget, "exhausted", lambda _self: True)
    config = _config().model_copy(update={"budget_eur": 1.0})

    _run(
        "b1",
        AppClient(config, transport=FakeApp().transport),
        _scripted_sim(config, []),
        config=config,
        kinds="study",
        only_names=_names("study", 1),
    )

    cand = pick(load_personas(), kinds=["study"], n=1)[0]
    outcome = _outcomes("b1")[interview_name("b1", cand)]
    assert outcome.status == "budget"
    assert judged == []
    with _db() as db:
        [row] = trial_rows(BatchStore(db), "b1")
    assert row.judges == {}
    assert _batch_row("b1").budget_exhausted is True


def test_a_failed_final_cost_read_still_finishes_the_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fail(_self: object) -> None:
        raise httpx.ConnectError("app down")

    monkeypatch.setattr(driver.Budget, "refresh", fail)
    monkeypatch.setattr(driver.Budget, "exhausted", lambda _self: True)
    config = _config().model_copy(update={"budget_eur": 1.0})

    _run(
        "b1",
        AppClient(config, transport=FakeApp().transport),
        _scripted_sim(config, []),
        config=config,
        kinds="study",
        only_names=_names("study", 1),
    )

    row = _batch_row("b1")
    assert row.finished_at is not None
    assert row.budget_exhausted is True


def test_a_stalled_capability_interview_exits_0_and_builds_the_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A negative cap stalls on the first oracle attempt whatever the closure bonus.
    monkeypatch.setenv("CONSOLE_MAX_ORACLE", "-1")
    fake, _ = _studies(1)
    config = _config()

    rc = _run(
        "b2",
        AppClient(config, transport=fake.transport),
        _scripted_sim(config, ["Go ahead and run it."]),
        kinds="study",
        only_names=_names("study", 1),
        until="results",
    )

    assert rc == 0
    cand = pick(load_personas(), kinds=["study"], n=1)[0]
    assert _outcomes("b2")[interview_name("b2", cand)].status == "stalled"
    [row] = _rows("b2")
    assert (row.tier, row.status, row.passed) == ("capability", "stalled", False)
    digest = _digest("b2")
    assert "## capability" in digest
    assert "pass rate: 0%" in digest


def _run_failing_regression(
    monkeypatch: pytest.MonkeyPatch, *, gate: bool, batch: str
) -> int:
    monkeypatch.setenv("CONSOLE_MAX_ORACLE", "-1")
    only = _names("study", 1)
    real = load_personas
    monkeypatch.setattr(
        worker,
        "load_personas",
        lambda: [p.model_copy(update={"tier": "regression"}) for p in real()],
    )
    if gate:
        _put_settings(Settings(k=1, threshold=1.0))
    fake, _ = _studies(1)
    config = _config()

    rc = _run(
        batch,
        AppClient(config, transport=fake.transport),
        _scripted_sim(config, ["Go ahead and run it."]),
        kinds="study",
        only_names=only,
        until="results",
    )

    [row] = _rows(batch)
    assert (row.tier, row.passed) == ("regression", False)
    return rc


def test_the_exit_code_is_1_when_the_regression_gate_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _run_failing_regression(monkeypatch, gate=True, batch="b4") == 1


def test_gate_is_inert_without_k_and_the_digest_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rc = _run_failing_regression(monkeypatch, gate=False, batch="b4i")
    assert rc == 0
    assert "gate: inert (k or threshold unset)" in _digest("b4i")


def test_chat_interviews_run_side_by_side() -> None:
    fake = FakeApp()
    for _ in range(3):
        session_id = uuid4()
        fake.queue_session_id(session_id)
        fake.script(session_id, [FakeTurn(text="Cheapest plants run first.")])
    in_flight = 0
    max_in_flight = 0

    async def counting_handler(request: httpx.Request) -> httpx.Response:
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        try:
            await asyncio.sleep(0.01)
            return await fake.handler(request)
        finally:
            in_flight -= 1

    config = _config()
    rc = _run(
        "b3",
        AppClient(config, transport=httpx.MockTransport(counting_handler)),
        _chatty_sim(config),
        kinds="concept",
        only_names=_names("concept", 3),
    )

    assert rc == 0
    assert _statuses(_rows("b3")) == ["complete"] * 3
    assert 1 < max_in_flight <= 4


def test_one_interviews_persist_failure_does_not_sink_its_siblings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake, _ = _studies(2)
    config = _config()
    cands = pick(load_personas(), kinds=["study"], n=2)
    failing_name = interview_name("bfail", cands[0])
    other_name = interview_name("bfail", cands[1])

    real_persist = driver._persist

    async def flaky_persist(interview: Any, outcome: Outcome, plan: Any) -> Any:
        if interview.name == failing_name:
            msg = "disk exploded"
            raise RuntimeError(msg)
        return await real_persist(interview, outcome, plan)

    monkeypatch.setattr(driver, "_persist", flaky_persist)

    rc = _run(
        "bfail",
        AppClient(config, transport=fake.transport),
        _scripted_sim(config, ["hello", "hello"]),
        kinds="study",
        only_names=_names("study", 2),
    )

    # a failed step is best-effort, so the batch still exits 0
    assert rc == 0
    outcomes = _outcomes("bfail")
    assert set(outcomes) == {failing_name, other_name}
    assert all(o.status == "complete" for o in outcomes.values())
    # the failing interview never got its metrics, its sibling did
    assert outcomes[failing_name].metrics is None
    assert outcomes[other_name].metrics is not None


# chat kinds


def test_run_concept_persona_records_metrics_and_report_charts() -> None:
    fake = FakeApp()
    session_id = uuid4()
    fake.queue_session_id(session_id)
    report_id = uuid4()
    fake.reports[report_id] = {
        "id": str(report_id),
        "name": "Merit order",
        "kind": "report",
        "body": {"markdown": 'gist\n\n::chart{source="statistics"}\n'},
    }
    fake.script(
        session_id,
        [
            FakeTurn(
                text="Cheapest plants run first.",
                tool_calls=["create_figure"],
                charts=[chart_ref_part("f1")],
                report_ids=[str(report_id)],
            )
        ],
    )
    config = _config()

    rc = _run(
        "b5",
        AppClient(config, transport=fake.transport),
        _scripted_sim(config, ["Why does gas set the price?", "DONE"]),
        kinds="concept",
        only_names="merit-order",
    )

    assert rc == 0
    outcome = _outcomes("b5")["b5-concept-merit-order"]
    assert outcome.kind == "concept"
    assert outcome.status == "complete"
    assert outcome.report_ids == [str(report_id)]
    assert outcome.charts == 1
    assert outcome.metrics is not None
    assert outcome.metrics.tool_calls == {"create_figure": 1}
    assert outcome.metrics.charts == 1
    assert outcome.metrics.report_charts == 1
    assert outcome.metrics.must_not_hits == []
    assert _manifest("b5").kinds == ["concept"]
    assert _manifest("b5").planned_trials == 1
    assert fake.workflow_requested == set()


def _run_chat(
    fake: FakeApp,
    *,
    sessions: int = 1,
    batch: str = "pin",
    assistant_cost: int | None = None,
    config: ConsoleConfig | None = None,
    **request: Any,
) -> int:
    """Run the first concept persona (or what `request` picks) against `fake`,
    which gets `sessions` scripted chat sessions."""
    config = config or _config()
    for _ in range(sessions):
        session_id = uuid4()
        fake.queue_session_id(session_id)
        if assistant_cost is not None:
            fake.set_session_cost(session_id, assistant_cost)
        fake.script(session_id, [FakeTurn(text="Cheapest plants run first.")])
    request = {"kinds": "concept", "only_names": _names("concept", 1), **request}
    return _run(
        batch,
        AppClient(config, transport=fake.transport),
        _chatty_sim(config),
        config=config,
        **request,
    )


def test_manifest_is_pinned_from_the_version_endpoint() -> None:
    fake = FakeApp()
    fake.app_version = "1.0.dev3+g1a2b3c4"
    _run_chat(fake)

    manifest = _manifest("pin")
    assert manifest.app_commit == "1a2b3c4"
    assert manifest.assistant_models == {"chat": "gpt-test"}
    assert manifest.sim_model
    assert manifest.judge_model == manifest.sim_model
    assert manifest.console_version
    assert (manifest.workers, manifest.study_workers) == (4, 1)


def test_a_session_on_another_model_is_recorded_infra() -> None:
    fake = FakeApp()
    fake.session_models = {"chat": "drifted"}
    _run_chat(fake)

    [outcome] = _outcomes("pin").values()
    assert outcome.status == "infra"
    assert outcome.error == ("chat model drifted differs from the manifest's gpt-test")
    assert outcome.passed is None
    assert outcome.trial_key


def test_the_configured_assistant_model_is_pinned_and_asked_for() -> None:
    fake = FakeApp()
    config = _config().model_copy(update={"node_models": {"chat": "other"}})
    _run_chat(fake, config=config)

    assert _manifest("pin").assistant_models == {"chat": "other"}
    [outcome] = _outcomes("pin").values()
    assert outcome.assistant_models == {"chat": "other"}


def test_trials_run_each_persona_n_times_under_distinct_names() -> None:
    _run_chat(FakeApp(), sessions=2, trials=2)

    outcomes = [_outcomes("pin")[name] for name in sorted(_outcomes("pin"))]
    assert [o.name.rsplit("-", 1)[1] for o in outcomes] == ["t0", "t1"]
    assert [o.trial_index for o in outcomes] == [0, 1]
    assert outcomes[0].trial_key != outcomes[1].trial_key


def test_aa_runs_twice_the_trials_and_the_digest_has_the_aa_section() -> None:
    rc = _run_chat(FakeApp(), sessions=4, aa=True, trials=2)

    assert rc == 0
    names = sorted(_outcomes("pin"))
    assert [n.rsplit("-", 1)[1] for n in names] == ["t0", "t1", "t2", "t3"]
    digest = _digest()
    assert "## A/A" in digest
    assert "noise floor" in digest
    assert _manifest("pin").aa is True
    assert _manifest("pin").planned_trials == 4
    assert _batch_row("pin").aa


def test_reuse_runs_no_interview_for_a_recorded_trial() -> None:
    fake = FakeApp()
    _run_chat(fake)
    sessions_before = len(fake.session_records)

    code = _run_chat(fake, sessions=0, batch="again", reuse=True)

    assert code == 0
    assert len(fake.session_records) == sessions_before
    with _db() as db:
        store = BatchStore(db)
        [row] = trial_rows(store, "again")
        [origin] = trial_rows(store, "pin")
    assert row.reused is True
    assert row.trial_id == origin.trial_id
    assert row.status == origin.status
    assert row.interview != origin.interview


def test_the_reuse_window_is_the_configured_days() -> None:
    fake = FakeApp()
    _run_chat(fake)
    with _db() as db:
        db.conn.execute("UPDATE trials SET recorded_at = '2020-01-01T00:00:00.000000Z'")
        db.conn.commit()

    _run_chat(fake, batch="again", reuse=True)

    with _db() as db:
        [row] = trial_rows(BatchStore(db), "again")
    assert row.reused is False


def test_a_run_records_its_interview_in_the_store() -> None:
    _run_chat(FakeApp())

    with _db() as db:
        store = BatchStore(db)
        [row] = trial_rows(store, "pin")
        membership = store.membership()
    assert row.reused is False
    assert row.status == "complete"
    assert row.trial_key
    assert row.judges["fidelity"]
    assert membership[row.session_id].interview == row.interview


def test_judge_tokens_record_the_fidelity_usage() -> None:
    _run_chat(FakeApp())

    with _db() as db:
        [row] = trial_rows(BatchStore(db), "pin")
    usage = row.judges["fidelity"]["usage"]
    assert usage["input"] > 0
    assert row.judge_tokens.input == usage["input"]
    assert row.judge_tokens.output == usage["output"]


def test_a_priced_run_records_judge_tokens_and_the_summed_cost() -> None:
    sim_model = ConsoleConfig().sim_model
    _put_prices({"gpt-test": _price(1000.0), sim_model: _price(1000.0)})
    _run_chat(FakeApp(), assistant_cost=1_500_000)

    assert set(_manifest("pin").prices) == {sim_model}
    with _db() as db:
        [row] = trial_rows(BatchStore(db), "pin")
    assert row.judge_tokens.input > 0
    assert row.cost_parts is not None
    parts = row.cost_parts
    assert parts.assistant == pytest.approx(1.5)
    assert parts.sim is not None
    assert parts.judge is not None
    assert parts.unpriced == []
    assert row.cost_eur == pytest.approx(
        parts.assistant + parts.sim + parts.judge + (parts.core_hours or 0.0)
    )
    assert "unpriced: none" in _digest()


def test_an_instance_billing_in_another_currency_refuses_the_batch(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeApp()
    fake.currency = "USD"
    code = _run_chat(fake)

    assert code == 2
    assert (
        "instance bills in USD, the console's eur columns and caps need EUR"
        in capsys.readouterr().err
    )
    with _db() as db:
        assert trial_rows(BatchStore(db), "pin") == []


def test_the_manifest_records_the_instance_currency() -> None:
    _run_chat(FakeApp())
    assert _manifest("pin").currency == "EUR"


def test_an_unpriced_sim_model_leaves_its_part_empty_and_the_digest_names_it() -> None:
    _put_prices({"gpt-test": _price(1000.0)})
    _run_chat(FakeApp(), assistant_cost=1_000_000)

    sim_model = ConsoleConfig().sim_model
    with _db() as db:
        [row] = trial_rows(BatchStore(db), "pin")
    assert row.cost_parts is not None
    assert row.cost_parts.sim is None
    assert row.cost_parts.assistant is not None
    assert sim_model in row.cost_parts.unpriced
    assert f"unpriced: {sim_model}" in _digest()


def test_tier_runs_only_that_tier() -> None:
    code = _run_chat(
        FakeApp(), tier="capability", only_names=_names("concept", 1, "capability")
    )

    assert code == 0
    assert {row.tier for row in _rows()} == {"capability"}


# caps and drift: two studies, which the worker runs one after the other


def _two_studies(**request: Any) -> list[TrialRow]:
    _run_studies(2, **request)
    return _rows()


def test_a_token_cap_stops_new_interviews_after_the_first() -> None:
    rows = _two_studies(token_cap=1)

    assert _statuses(rows) == ["budget", "complete"]
    [skipped] = [r for r in rows if r.status == "budget"]
    assert skipped.error is not None
    assert "token cap reached" in skipped.error
    row = _batch_row("pin")
    assert row.cap_tokens_spent is not None
    assert row.cap_tokens_spent > 1
    manifest = _manifest("pin")
    assert manifest.token_cap == 1
    assert manifest.eur_cap is None


def test_an_eur_cap_stops_new_interviews_after_the_first() -> None:
    sim_model = ConsoleConfig().sim_model
    _put_prices({"gpt-test": _price(1000.0), sim_model: _price(1000.0)})
    rows = _two_studies(eur_cap=0.0001)

    assert _statuses(rows) == ["budget", "complete"]
    [skipped] = [r for r in rows if r.status == "budget"]
    assert skipped.error is not None
    assert "EUR cap reached" in skipped.error
    assert _manifest("pin").eur_cap == 0.0001
    row = _batch_row("pin")
    assert row.cap_eur_spent is not None
    assert row.cap_eur_spent > 0.0001


def test_reused_trials_add_nothing_to_the_caps() -> None:
    _run_chat(FakeApp())

    _run_chat(FakeApp(), sessions=0, batch="again", reuse=True, token_cap=1)

    assert _batch_row("again").cap_tokens_spent == 0
    assert _statuses(_rows("again")) == ["complete"]


def test_a_batch_with_no_caps_records_its_spend_and_no_cap() -> None:
    _run_chat(FakeApp())

    manifest = _manifest("pin")
    assert manifest.token_cap is None
    assert manifest.eur_cap is None
    row = _batch_row("pin")
    assert row.cap_tokens_spent is not None
    assert row.cap_tokens_spent > 0
    assert row.cap_eur_spent == 0
    assert row.cost_eur is None
    assert row.commit_drift is None


def _drift_run(queue: list[str | int | None]) -> list[TrialRow]:
    fake, _ = _studies(2)
    fake.app_version = "1.0+gaaa111"
    # Reads in order: the pin, then one before each interview.
    fake.version_queue = queue
    _run_studies(2, fake=fake)
    return _rows()


def test_a_changed_app_commit_ends_the_batch_as_infra() -> None:
    rows = _drift_run(["1.0+gaaa111", "1.0+gaaa111", "1.0+gbbb222"])

    assert _statuses(rows) == ["complete", "infra"]
    [cut] = [r for r in rows if r.status == "infra"]
    assert cut.error == "app commit changed"
    drift = _manifest("pin").commit_drift
    assert drift == CommitDrift(pinned="aaa111", seen="bbb222")
    assert "commit drift: aaa111 -> bbb222" in _digest()


def test_an_unchanged_app_commit_runs_every_interview() -> None:
    rows = _drift_run([])

    assert _statuses(rows) == ["complete", "complete"]
    assert _manifest("pin").commit_drift is None
    assert "commit drift" not in _digest()


def test_a_failed_version_read_leaves_the_batch_running() -> None:
    rows = _drift_run(["1.0+gaaa111", 500])

    assert _statuses(rows) == ["complete", "complete"]


def test_a_branched_persona_records_one_leaf_per_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    persona = _cand(
        branches=[{"point": "ask:scope", "answers": ["eu", "de"]}], branch_budget=2
    )
    monkeypatch.setattr(worker, "load_personas", lambda: [persona])
    fake = FakeApp()
    trunk, eu, de = (uuid4() for _ in range(3))
    for session_id in (trunk, eu, de):
        fake.queue_session_id(session_id)
    card = {
        "type": "ask",
        "questions": [
            {
                "id": "id-scope",
                "kind": "choice",
                "key": "scope",
                "question": "Which scope?",
                "options": [
                    {"value": "eu", "label": "eu"},
                    {"value": "de", "label": "de"},
                ],
            }
        ],
    }
    fake.script(
        trunk,
        [FakeTurn(text="scope?", parts=[{"type": "text", "text": "scope?"}, card])],
    )
    fake.script(eu, [FakeTurn(text="done eu")])
    fake.script(de, [FakeTurn(text="done de")])
    config = _config()

    code = _run(
        "br",
        AppClient(config, transport=fake.transport),
        _scripted_sim(config, ["Hello there.", "Anything.", "Anything."]),
        kinds="study",
        only_names=persona.key,
        until="results",
    )

    with _db() as db:
        store = BatchStore(db)
        rows = trial_rows(store, "br")
        trees = stored_trees(store, "br")
    assert code == 0
    assert sorted(r.case_name for r in rows) == [
        f"{persona.key}+de",
        f"{persona.key}+eu",
    ]
    assert len({r.trial_key for r in rows}) == 2
    assert {r.session_id for r in rows} == {str(eu), str(de)}
    [(case, index, tree)] = trees
    assert (case, index) == (persona.key, 0)
    assert [c.answer for c in tree.children] == ["eu", "de"]
