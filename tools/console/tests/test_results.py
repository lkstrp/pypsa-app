from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

from console.client import TokenTotals
from console.evals import digest, results
from console.evals.gate import regression_gate
from tests.helpers.trial_rows import T0, batch_manifest, trial_row

if TYPE_CHECKING:
    import pytest


def test_uncounted_counts_each_status_including_budget() -> None:
    rows = [
        trial_row("a"),
        trial_row("b", status="sim-error", passed=None),
        trial_row("c", status="infra", passed=None),
        trial_row("d", status="infra", passed=None),
        trial_row("e", status="budget", passed=None),
    ]
    numbers = digest.tier_numbers("capability", rows, 1)
    assert numbers.uncounted == {"sim-error": 1, "infra": 2, "budget": 1}
    assert (numbers.trials, numbers.counted, numbers.passed) == (5, 1, 1)


def test_pass_rate_and_interval_match_the_digest() -> None:
    rows = [
        trial_row(f"c{i}", j, passed=(i + j) % 3 != 0)
        for i in range(12)
        for j in range(3)
    ]
    numbers = digest.tier_numbers("capability", rows, 7)
    line = digest._tier_section("capability", rows, 7)[2]
    assert numbers.pass_rate is not None
    assert numbers.interval is not None
    lo, hi = numbers.interval
    expected = (
        f"pass rate: {round(numbers.pass_rate * 100)}% "
        f"[{round(lo * 100)}%-{round(hi * 100)}%] "
        f"({numbers.passed}/{numbers.counted} counted)"
    )
    assert line == expected


def test_pass_k_is_none_with_single_trials() -> None:
    numbers = digest.tier_numbers("capability", [trial_row("a"), trial_row("b")], 1)
    assert numbers.pass_k is None
    assert numbers.pass_k_cases == 0


def test_pass_k_is_the_share_of_repeated_cases_passing_all() -> None:
    rows = [
        trial_row("a", 0),
        trial_row("a", 1),
        trial_row("b", 0),
        trial_row("b", 1, passed=False),
    ]
    numbers = digest.tier_numbers("capability", rows, 1)
    assert numbers.pass_k == 0.5
    assert numbers.pass_k_cases == 2


def test_cache_hit_rate_on_zero_input_is_none() -> None:
    assert results.cache_stats(TokenTotals(), 3, 1.0).cache_hit_rate is None


def test_cache_hit_rate_is_cache_read_over_input() -> None:
    stats = results.cache_stats(TokenTotals(input=200, cache_read=50), 2, 1.0)
    assert stats.cache_hit_rate == 0.25
    assert stats.cost_per_turn == 0.5


def test_cost_per_turn_is_none_without_turns_or_cost() -> None:
    assert results.cache_stats(TokenTotals(), 0, 1.0).cost_per_turn is None
    assert results.cache_stats(TokenTotals(), 2, None).cost_per_turn is None


def test_unpriced_merges_the_console_and_app_names() -> None:
    manifest = batch_manifest()
    rows = [trial_row("a", unpriced=["app-model"]), trial_row("b", unpriced=[])]
    names = digest.unpriced(manifest, rows)
    assert "app-model" in names
    assert names == sorted(names)
    assert {"sim-1", "judge-1"} <= set(names)


def test_batch_spend_sums_costs_tokens_and_turns() -> None:
    rows = [
        trial_row("a", cost=1.0, turns=2, tokens=TokenTotals(input=10, cache_read=5)),
        trial_row("b", cost=None, turns=3, tokens=TokenTotals(input=10)),
    ]
    spend = results.batch_spend(batch_manifest(), rows)
    assert spend.cost_eur == 1.0
    assert spend.turns == 5
    assert spend.tokens.input == 20
    assert spend.cache.cache_hit_rate == 0.25
    assert spend.cache.cost_per_turn == 0.2
    assert results.batch_spend(batch_manifest(), [trial_row("a")]).cost_eur is None


def test_batch_spend_leaves_out_reused_rows() -> None:
    reused = trial_row("b", cost=5.0, turns=4, tokens=TokenTotals(input=40)).model_copy(
        update={"reused": True}
    )
    spend = results.batch_spend(
        batch_manifest(), [trial_row("a", cost=1.0, turns=2), reused]
    )
    assert (spend.cost_eur, spend.turns, spend.tokens.input) == (1.0, 2, 0)
    assert results.batch_spend(batch_manifest(), [reused]).cost_eur is None


def test_batch_numbers_has_a_tier_per_tier() -> None:
    rows = [trial_row("a"), trial_row("b", tier="regression")]
    numbers = results.batch_numbers(
        batch_manifest(), rows, regression_gate(rows, None, None)
    )
    assert [t.tier for t in numbers.tiers] == ["capability", "regression"]
    assert numbers.aa is None
    assert numbers.gate.inert


def test_a_recovered_and_a_now_failing_case_are_detected() -> None:
    base = [trial_row("a", passed=False), trial_row("b", passed=True)]
    head = [
        trial_row("a", passed=True, batch="b2"),
        trial_row("b", passed=False, batch="b2"),
    ]
    change = results.compare("b1", base, "b2", head)
    assert [(f.case_name, f.change) for f in change.flips] == [
        ("a", "recovered"),
        ("b", "now_failing"),
    ]
    assert change.flips[0].before_passed == 0
    assert change.flips[0].after_counted == 1
    assert (change.base, change.head) == ("b1", "b2")


def test_missing_or_uncounted_cases_are_no_flip() -> None:
    base = [trial_row("a", passed=False), trial_row("c", passed=None, status="infra")]
    head = [trial_row("b"), trial_row("c", passed=True)]
    assert results.compare("b1", base, "b2", head).flips == []


def test_a_case_fails_when_any_counted_trial_fails() -> None:
    rows = [
        trial_row("a", 0),
        trial_row("a", 1, passed=False),
        trial_row("b", 0, passed=None),
    ]
    assert results.case_verdicts(rows) == {"a": False}


def test_a_tier_only_in_head_has_no_before_or_diff() -> None:
    head = [trial_row("a", tier="regression", batch="b2")]
    deltas = results.compare("b1", [trial_row("a")], "b2", head).tiers
    by_tier = {d.tier: d for d in deltas}
    assert by_tier["regression"].before is None
    assert by_tier["regression"].diff is None
    assert by_tier["regression"].after == 1.0
    assert by_tier["capability"].after is None


def test_tier_diff_is_after_minus_before() -> None:
    base = [trial_row("a", passed=False), trial_row("b")]
    head = [trial_row("a", batch="b2"), trial_row("b", batch="b2")]
    delta = results.compare("b1", base, "b2", head).tiers[0]
    assert (delta.before, delta.after, delta.diff) == (0.5, 1.0, 0.5)


def test_flips_sort_by_tier_then_case() -> None:
    base = [
        trial_row("z", passed=False),
        trial_row("a", passed=False, tier="regression"),
    ]
    head = [trial_row("z", batch="b2"), trial_row("a", batch="b2", tier="regression")]
    flips = results.compare("b1", base, "b2", head).flips
    assert [(f.tier, f.case_name) for f in flips] == [
        ("capability", "z"),
        ("regression", "a"),
    ]


def test_case_history_keeps_the_row_order_of_batches() -> None:
    later = T0 + timedelta(days=1)
    rows = [
        # Newest batch first, as the store returns them; b3 reused an older
        # trial, so its recorded_at is the oldest.
        trial_row("a", 0, batch="b3", at=T0 - timedelta(days=1)),
        trial_row("a", 0, batch="b2", at=later),
        trial_row(
            "a",
            1,
            batch="b2",
            status="infra",
            passed=None,
            at=later - timedelta(hours=1),
        ),
        trial_row("a", 0, batch="b1"),
        trial_row("a", 1, batch="b1", passed=False),
    ]
    history = results.case_history(rows)
    assert [h.batch for h in history] == ["b3", "b2", "b1"]
    assert (history[2].passed, history[2].counted, len(history[2].trials)) == (1, 2, 2)
    assert (history[1].counted, history[1].recorded_at) == (1, later)


def test_compare_runs_no_bootstrap(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: object, **kwargs: object) -> None:
        raise AssertionError("bootstrap ran")

    monkeypatch.setattr(digest, "interval", boom)
    base = [trial_row("a", passed=True), trial_row("b", passed=False)]
    head = [trial_row("a", passed=False), trial_row("b", passed=True)]

    change = results.compare("b1", base, "b2", head)

    assert change.tiers[0].before == 0.5
    assert len(change.flips) == 2
