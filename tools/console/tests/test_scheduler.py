from datetime import UTC, datetime

from console.api.scheduler import (
    batch_id,
    is_due,
    trials_for,
    unchanged,
)
from console.evals.pins import Target
from console.evals.report import BatchManifest
from console.store.schedules import Schedule, Settings


def at(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


def schedule(**kw: object) -> Schedule:
    base = {
        "id": 3,
        "name": "regression nightly",
        "schedule": "0 2 * * *",
        "tier": "regression",
        "trials": None,
        "until": "bundle",
        "reuse": True,
        "enabled": True,
        "created_at": "2026-03-01T00:00:00+00:00",
        "updated_at": "2026-03-01T00:00:00+00:00",
    }
    return Schedule(**{**base, **kw})


def test_nightly_that_ran_yesterday_is_due_after_two() -> None:
    last = at(2026, 3, 4, 2, 0)
    t = schedule()
    assert not is_due(t, last, at(2026, 3, 5, 1, 59))
    assert is_due(t, last, at(2026, 3, 5, 2, 0))
    assert is_due(t, last, at(2026, 3, 5, 9, 0))


def test_never_ran_is_not_due_for_slots_before_updated_at() -> None:
    t = schedule(updated_at="2026-03-05T05:00:00+00:00")
    assert not is_due(t, None, at(2026, 3, 5, 6, 0))
    assert is_due(t, None, at(2026, 3, 6, 2, 0))


def test_an_older_last_start_does_not_back_fire_before_updated_at() -> None:
    t = schedule(updated_at="2026-03-05T05:00:00+00:00")
    assert not is_due(t, at(2026, 3, 1, 2, 0), at(2026, 3, 5, 6, 0))


def test_a_recent_skipped_row_counts_as_last_start() -> None:
    t = schedule()
    assert not is_due(t, at(2026, 3, 5, 2, 0), at(2026, 3, 5, 12, 0))


def test_disabled_schedules_are_never_due() -> None:
    assert not is_due(schedule(enabled=False), None, at(2030, 1, 1))


def test_naive_stored_timestamps_are_read_as_utc() -> None:
    t = schedule(updated_at="2026-03-05T05:00:00")
    assert is_due(t, None, at(2026, 3, 6, 2, 0))


def pins_target() -> Target:
    return Target(
        app_commit="abc", assistant_models={"chat": "a"}, sim_model="s", judge_model="j"
    )


def manifest(**kw: object) -> BatchManifest:
    base = {
        "batch": "b",
        "started_at": at(2026, 3, 1),
        "app_commit": "abc",
        "assistant_models": {"chat": "a"},
        "sim_model": "s",
        "judge_model": "j",
    }
    return BatchManifest(**{**base, **kw})


def test_unchanged_needs_all_four_fields_equal() -> None:
    assert unchanged(pins_target(), manifest())
    for field in ("app_commit", "sim_model", "judge_model"):
        assert not unchanged(pins_target(), manifest(**{field: "other"}))
    other = manifest(assistant_models={"chat": "other"})
    assert not unchanged(pins_target(), other)


def test_unchanged_is_false_without_last_or_with_a_missing_field() -> None:
    assert not unchanged(pins_target(), None)
    target = pins_target().model_copy(update={"app_commit": None})
    assert not unchanged(target, manifest(app_commit=None))


def test_batch_id_format() -> None:
    assert batch_id(schedule(), at(2026, 3, 5, 2, 0, 7)) == "s3-20260305T020007Z"


def test_trials_for_null_uses_k_else_one() -> None:
    assert trials_for(schedule(), Settings(k=3)) == 3
    assert trials_for(schedule(), Settings()) == 1
    assert trials_for(schedule(trials=2), Settings(k=3)) == 2
