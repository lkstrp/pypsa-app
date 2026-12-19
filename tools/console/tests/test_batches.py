"""The batch store: recording, the reuse window, membership and rows."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest

from console.client import TokenTotals
from console.evals.branching import BranchNode, BranchStep
from console.evals.gate import regression_gate
from console.evals.outcome import ExpectationResult, Outcome
from console.evals.personas import BranchAnswer
from console.evals.pricing import CostParts
from console.evals.records import (
    record,
    record_tree,
    start_batch,
    stored_trees,
    trial_rows,
)
from console.evals.report import BatchManifest
from console.store.batches import BatchRequest, BatchState, BatchStore
from console.store.db import open_db

if TYPE_CHECKING:
    from collections.abc import Iterator

T0 = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)


@pytest.fixture
def store() -> Iterator[BatchStore]:
    db = open_db(Path(":memory:"))
    opened = BatchStore(db)
    yield opened
    db.close()


def _outcome(**overrides: Any) -> Outcome:
    defaults: dict[str, Any] = {
        "name": "b1-case",
        "batch": "b1",
        "kind": "concept",
        "key": "case",
        "assistant_models": {"chat": "m"},
        "session_id": uuid4(),
        "project_id": uuid4(),
        "status": "complete",
        "passed": True,
        "expectations": [
            ExpectationResult(
                name="stage", expected="results", observed="results", result="pass"
            )
        ],
        "error": None,
        "turns_used": 2,
        "wall_seconds": 1.0,
        "tokens": TokenTotals(input=100, output=50),
        "sim_tokens": TokenTotals(input=10, output=5),
    }
    defaults.update(overrides)
    return Outcome.model_validate(defaults)


def test_record_round_trips_through_rows(store: BatchStore) -> None:
    outcome = _outcome(tier="regression")
    record(
        store,
        "b1",
        outcome,
        "key-1",
        2,
        judges={"fidelity": {"leaked": "no"}},
        cost_eur=1.5,
        at=T0,
    )

    [row] = trial_rows(store, "b1")

    assert row.case_name == "case"
    assert row.kind == "concept"
    assert row.tier == "regression"
    assert row.trial_index == 2
    assert row.trial_key == "key-1"
    assert row.interview == "b1-case"
    assert row.status == "complete"
    assert row.passed is True
    assert row.reused is False
    assert row.cost_eur == 1.5
    assert row.tokens == TokenTotals(input=100, output=50)
    assert row.sim_tokens == TokenTotals(input=10, output=5)
    assert row.expectations == outcome.expectations
    assert row.judges == {"fidelity": {"leaked": "no"}}
    assert row.recorded_at == T0


def test_a_none_passed_and_cost_stay_none(store: BatchStore) -> None:
    record(store, "b1", _outcome(status="infra", passed=None), "k", 0)

    [row] = trial_rows(store, "b1")

    assert row.passed is None
    assert row.cost_eur is None


def test_rows_are_per_batch_and_recording_again_replaces(store: BatchStore) -> None:
    record(store, "b1", _outcome(), "k", 0)
    record(store, "b1", _outcome(status="stalled", passed=False), "k", 0)
    record(store, "b2", _outcome(name="b2-case", batch="b2"), "k", 0)

    assert [r.status for r in trial_rows(store, "b1")] == ["stalled"]
    assert len(trial_rows(store, "b2")) == 1


def test_find_trial_window_edges(store: BatchStore) -> None:
    record(store, "b1", _outcome(), "k", 0, at=T0)

    assert store.find_trial("k", T0) is not None
    assert store.find_trial("k", T0 + timedelta(microseconds=1)) is None
    assert store.find_trial("k", T0 - timedelta(days=7)) is not None
    assert store.find_trial("other", T0 - timedelta(days=7)) is None


def test_find_trial_skips_infra_and_takes_the_newest(store: BatchStore) -> None:
    record(store, "b1", _outcome(name="old"), "k", 0, at=T0)
    record(
        store,
        "b2",
        _outcome(name="mid", status="stalled"),
        "k",
        0,
        at=T0 + timedelta(1),
    )
    record(
        store,
        "b3",
        _outcome(name="new", status="infra", passed=None),
        "k",
        0,
        at=T0 + timedelta(2),
    )

    found = store.find_trial("k", T0)

    assert found is not None
    assert found.interview == "mid"


def test_find_trial_skips_cap_skipped_budget_trials(store: BatchStore) -> None:
    record(
        store,
        "b1",
        _outcome(status="budget", passed=None),
        "k",
        0,
        at=T0 + timedelta(1),
    )

    assert store.find_trial("k", T0) is None


def test_a_reused_interview_points_at_the_trial(store: BatchStore) -> None:
    record(store, "b1", _outcome(), "k", 0, at=T0)
    found = store.find_trial("k", T0)
    assert found is not None

    store.record_reused("b2", "b2-case", found)

    [row] = trial_rows(store, "b2")
    assert row.reused is True
    assert row.trial_id == found.trial_id
    assert row.interview == "b2-case"
    assert row.origin_batch == "b1"
    assert row.status == "complete"
    # A reuse is never itself the thing a later reuse points at.
    again = store.find_trial("k", T0)
    assert again is not None
    assert again.interview == "b1-case"


def test_re_recording_a_batch_with_reuse_keeps_its_own_trial(
    store: BatchStore,
) -> None:
    record(store, "b1", _outcome(), "k", 0, at=T0)
    found = store.find_trial("k", T0)
    assert found is not None

    store.record_reused("b1", "b1-case", found)

    [row] = trial_rows(store, "b1")
    assert row.reused is False
    assert row.trial_id == found.trial_id
    assert row.status == "complete"
    # The trial stays findable for later reuse.
    assert store.find_trial("k", T0) is not None


def test_re_running_a_batch_keeps_the_trial_another_batch_reused(
    store: BatchStore,
) -> None:
    record(store, "b1", _outcome(), "k", 0, at=T0)
    found = store.find_trial("k", T0)
    assert found is not None
    store.record_reused("b2", "b2-case", found)

    record(store, "b1", _outcome(status="stalled", passed=False), "k", 0, at=T0)

    [reused] = trial_rows(store, "b2")
    assert reused.trial_id == found.trial_id
    assert reused.status == "complete"
    assert [r.status for r in trial_rows(store, "b1")] == ["stalled"]


def test_membership_maps_sessions_and_skips_reuses(store: BatchStore) -> None:
    outcome = _outcome(status="stalled")
    record(store, "b1", outcome, "k", 0, at=T0)
    found = store.find_trial("k", T0)
    assert found is not None
    store.record_reused("b2", "b2-case", found)

    membership = store.membership()

    assert list(membership) == [str(outcome.session_id)]
    member = membership[str(outcome.session_id)]
    assert (member.batch, member.interview, member.status) == (
        "b1",
        "b1-case",
        "stalled",
    )


def test_a_batch_is_started_and_finished(store: BatchStore) -> None:
    manifest = BatchManifest(batch="b1", started_at=T0)
    start_batch(store, manifest)
    store.finish_batch("b1", T0 + timedelta(hours=1))

    row = store._conn.execute("SELECT * FROM batches").fetchone()
    assert row["batch"] == "b1"
    assert row["finished_at"] is not None
    assert BatchManifest.model_validate_json(row["manifest"]) == manifest


def test_expired_interviews_and_mark_deleted(store: BatchStore) -> None:
    old = _outcome(name="b1-old", key="old")
    fresh = _outcome(name="b1-fresh", key="fresh")
    gone = _outcome(name="b1-gone", key="gone")
    nothing = _outcome(name="b1-none", key="none", session_id=None, project_id=None)
    record(store, "b1", old, "k-old", 0, at=T0)
    record(store, "b1", fresh, "k-fresh", 0, at=T0 + timedelta(days=10))
    record(store, "b1", gone, "k-gone", 0, at=T0)
    record(store, "b1", nothing, "k-none", 0, at=T0)
    [orig] = [r for r in trial_rows(store, "b1") if r.interview == "b1-old"]
    store.record_reused("b2", "b2-old", orig)
    store.mark_deleted("b1", "b1-gone", T0 + timedelta(days=1))

    expired = store.expired_interviews(T0 + timedelta(days=5))

    assert [(r.batch, r.interview) for r in expired] == [("b1", "b1-old")]


def test_record_keeps_judge_tokens_and_cost_parts(store: BatchStore) -> None:
    outcome = _outcome()
    parts = CostParts(assistant=1.0, judge=0.5)
    record(
        store,
        "b1",
        outcome,
        None,
        0,
        judge_tokens=TokenTotals(input=7, output=8),
        cost_parts=parts,
        at=T0,
    )
    [row] = trial_rows(store, "b1")
    assert row.judge_tokens == TokenTotals(input=7, output=8)
    assert row.cost_parts == parts


def _path(*ids: str) -> list[BranchStep]:
    return [
        BranchStep(point=f"ask:q{n}", answer=BranchAnswer(value=i, id=i, expect=None))
        for n, i in enumerate(ids)
    ]


def test_a_leaf_row_carries_its_path_and_case_name(store: BatchStore) -> None:
    path = _path("eu", "a")
    record(
        store,
        "b1",
        _outcome(name="b1-case+eu+a", branch_path=path, tier="regression"),
        "k",
        0,
    )
    record(store, "b1", _outcome(name="b1-plain", key="plain"), "k2", 0)

    rows = {row.interview: row for row in trial_rows(store, "b1")}

    assert rows["b1-case+eu+a"].case_name == "case+eu+a"
    assert rows["b1-case+eu+a"].branch_path == path
    assert rows["b1-plain"].case_name == "plain"
    assert rows["b1-plain"].branch_path == []


def test_trees_round_trip(store: BatchStore) -> None:
    tree = BranchNode(
        point="trunk",
        answer="",
        state="leaf",
        children=[
            BranchNode(point="ask:q0", answer="eu", state="leaf", name="b1-case+eu"),
            BranchNode(
                point="ask:q0", answer="de", state="cut", reason="cut by the budget"
            ),
        ],
    )
    record_tree(store, "b1", "case", 1, tree)
    record_tree(store, "b1", "case", 1, tree)
    record_tree(store, "b2", "case", 0, tree)

    assert stored_trees(store, "b1") == [("case", 1, tree)]
    assert stored_trees(store, "nope") == []


def test_the_gate_counts_per_leaf(store: BatchStore) -> None:
    record(
        store,
        "b1",
        _outcome(name="b1-c+eu", branch_path=_path("eu"), tier="regression"),
        "k1",
        0,
    )
    record(
        store,
        "b1",
        _outcome(
            name="b1-c+de",
            branch_path=_path("de"),
            tier="regression",
            passed=False,
        ),
        "k2",
        0,
    )

    result = regression_gate(trial_rows(store, "b1"), 1, 1.0)

    assert (result.passing, result.cases) == (1, 2)
    assert result.failed


def test_an_outcome_error_round_trips_through_rows(store: BatchStore) -> None:
    record(store, "b1", _outcome(status="infra", passed=None, error="boom"), "k", 0)
    record(store, "b1", _outcome(name="b1-ok", key="ok"), "k2", 0)

    rows = {row.interview: row for row in trial_rows(store, "b1")}

    assert rows["b1-case"].error == "boom"
    assert rows["b1-ok"].error is None


def _batch(
    store: BatchStore,
    name: str,
    hours: int,
    state: BatchState = "finished",
    *,
    schedule_id: int | None = None,
    tier: str | None = None,
) -> None:
    at = T0 + timedelta(hours=hours)
    store.enqueue(name, BatchRequest(schedule_id=schedule_id, tier=tier), at, "{}")
    store.set_state(name, state)


def test_enqueue_writes_the_trigger_and_a_skip_is_a_schedule(
    store: BatchStore,
) -> None:
    store.enqueue("a", BatchRequest(trigger="manual"), T0, "{}")
    store.enqueue("b", BatchRequest(), T0, "{}")
    store.record_skipped("c", None, "unchanged", T0, "{}")

    triggers = {r.batch: r.trigger for r in store.batch_rows()}

    assert triggers == {"a": "manual", "b": "schedule", "c": "schedule"}


def test_previous_batch_follows_the_schedule_and_skips_failures(
    store: BatchStore,
) -> None:
    _batch(store, "s1-old", 1, schedule_id=1, tier="x")
    _batch(store, "s2-other", 2, schedule_id=2, tier="x")
    _batch(store, "s1-failed", 3, "failed", schedule_id=1)
    _batch(store, "s1-cancelled", 4, "cancelled", schedule_id=1)
    _batch(store, "s1-head", 5, "running", schedule_id=1)
    _batch(store, "s1-later", 6, schedule_id=1)

    previous = store.previous_batch("s1-head")

    assert previous is not None
    assert previous.batch == "s1-old"
    assert store.previous_batch("s1-old") is None


def test_previous_batch_falls_back_to_the_tier(store: BatchStore) -> None:
    _batch(store, "t-old", 1, tier="regression")
    _batch(store, "t-other", 2, tier="capability")
    _batch(store, "t-head", 3, tier="regression")

    previous = store.previous_batch("t-head")

    assert previous is not None
    assert previous.batch == "t-old"


def test_previous_batch_is_none_for_skipped_and_queued_sources(
    store: BatchStore,
) -> None:
    _batch(store, "old", 1, schedule_id=1)
    _batch(store, "queued", 2, "queued", schedule_id=1)
    _batch(store, "skipped", 3, "skipped", schedule_id=1)

    assert store.previous_batch("queued") is None
    assert store.previous_batch("skipped") is None
    assert store.previous_batch("missing") is None


def test_previous_batch_of_a_failed_or_cancelled_source_is_found(
    store: BatchStore,
) -> None:
    _batch(store, "old", 1, schedule_id=1)
    _batch(store, "failed", 2, "failed", schedule_id=1)
    _batch(store, "cancelled", 3, "cancelled", schedule_id=1)

    for name in ("failed", "cancelled"):
        previous = store.previous_batch(name)
        assert previous is not None
        assert previous.batch == "old"


def test_active_lists_running_then_queued_in_order(store: BatchStore) -> None:
    _batch(store, "q2", 2, "queued")
    _batch(store, "done", 0)
    _batch(store, "q1", 1, "queued")
    _batch(store, "run", 3, "running")

    assert [r.batch for r in store.active()] == ["run", "q1", "q2"]


def test_recorded_count_counts_interviews(store: BatchStore) -> None:
    record(store, "b1", _outcome(name="b1-a", key="a"), "k", 0)
    record(store, "b1", _outcome(name="b1-b", key="b"), "k2", 0)

    assert store.recorded_count("b1") == 2
    assert store.recorded_count("nope") == 0


def test_last_finished_with_tier(store: BatchStore) -> None:
    _batch(store, "old", 1)
    _batch(store, "new", 2)
    _batch(store, "running", 3, "running")
    record(store, "old", _outcome(name="old-a", batch="old", tier="capability"), "k", 0)
    record(store, "new", _outcome(name="new-a", batch="new", tier="capability"), "k", 0)
    record(
        store,
        "running",
        _outcome(name="r-a", batch="running", tier="capability"),
        "k",
        0,
    )

    found = store.last_finished_with_tier("capability")

    assert found is not None
    assert found.batch == "new"
    assert store.last_finished_with_tier("regression") is None


def test_case_rows_keep_leaves_and_drop_lookalikes_newest_first(
    store: BatchStore,
) -> None:
    _batch(store, "b1", 1)
    _batch(store, "b2", 2)
    for batch, name, key in [
        ("b1", "foo", "foo"),
        ("b1", "foo+a", "foo+a"),
        ("b1", "foo_bar", "foo_bar"),
        ("b2", "foo", "foo"),
    ]:
        record(store, batch, _outcome(name=f"{batch}-{name}", key=key), "k", 0)

    rows = store.case_rows("foo")

    assert [(r.batch, r.case_name) for r in rows] == [
        ("b2", "foo"),
        ("b1", "foo"),
        ("b1", "foo+a"),
    ]
    assert [(r.batch, r.case_name) for r in store.case_rows("foo", batches=1)] == [
        ("b2", "foo")
    ]
    assert [r.batch for r in store.case_rows("foo", batches=2)] == ["b2", "b1", "b1"]


def test_latest_trees_takes_the_newest_batch(store: BatchStore) -> None:
    _batch(store, "b1", 1)
    _batch(store, "b2", 2)
    store.record_tree("b1", "case", 0, "t-old")
    store.record_tree("b2", "case", 1, "t1")
    store.record_tree("b2", "case", 0, "t0")

    assert store.latest_trees("case") == ("b2", [(0, "t0"), (1, "t1")])
    assert store.latest_trees("nope") is None
