"""Tests for the record, label and review-sample store."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from console.app import create_app
from console.config import ConsoleConfig
from console.store.db import open_db
from console.store.sessions import Label, SessionStore

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture
def sessions() -> Iterator[SessionStore]:
    db = open_db(Path(":memory:"))
    yield SessionStore(db)
    db.close()


def _label(*modes: str, outcome: str = "success", note: str = "") -> Label:
    return Label(
        outcome=outcome,
        outcome_confirmed=True,
        failure_modes=list(modes),
        note=note,
        labelled_at="2026-01-01T00:00:00Z",
    )


def test_a_record_round_trips_and_goes_stale_when_marked(
    sessions: SessionStore,
) -> None:
    sessions.put_record("s1", '{"a": 1}')

    assert sessions.record("s1") == ('{"a": 1}', False)
    sessions.mark_stale(["s1", "unknown"])
    assert sessions.record("s1") == ('{"a": 1}', True)
    assert sessions.record("unknown") is None

    sessions.put_record("s1", '{"a": 2}')
    assert sessions.record("s1") == ('{"a": 2}', False)


def test_mark_all_stale_flags_every_record(sessions: SessionStore) -> None:
    sessions.put_record("s1", "{}")
    sessions.put_record("s2", "{}")
    sessions.mark_all_stale()
    assert [sessions.record(s) for s in ("s1", "s2")] == [("{}", True), ("{}", True)]


def test_delete_record_removes_it(sessions: SessionStore) -> None:
    sessions.put_record("s1", "{}")
    sessions.delete_record("s1")
    assert sessions.record("s1") is None


def test_a_label_round_trips_and_a_re_put_overwrites_it(
    sessions: SessionStore,
) -> None:
    assert sessions.label("s1") is None
    first = _label("loop", note="a")
    assert sessions.put_label("s1", first) == first
    assert sessions.label("s1") == first

    second = _label("slow", outcome="failure", note="b")
    sessions.put_label("s1", second)

    assert sessions.label("s1") == second
    assert sessions.labels(["s1", "s2"]) == {"s1": second}


def test_failure_modes_are_the_sorted_distinct_union(sessions: SessionStore) -> None:
    sessions.put_label("s1", _label("slow", "loop"))
    sessions.put_label("s2", _label("loop", "wrong-tool"))

    assert sessions.failure_modes() == ["loop", "slow", "wrong-tool"]


def test_a_sample_is_idempotent_per_week(sessions: SessionStore) -> None:
    picks = [("s2", "signal"), ("s1", "random")]
    sessions.put_sample("2026-W01", picks)
    sessions.put_sample("2026-W01", [("s9", "random")])

    assert sessions.sample("2026-W01") == [("s1", "random"), ("s2", "signal")]
    assert sessions.sample("2026-W02") == []


def test_an_empty_sample_still_fixes_its_week(sessions: SessionStore) -> None:
    assert not sessions.has_sample("2026-W01")

    sessions.put_sample("2026-W01", [])
    sessions.put_sample("2026-W01", [("s9", "random")])

    assert sessions.has_sample("2026-W01")
    assert sessions.sample("2026-W01") == []


async def test_app_start_marks_every_stored_record_stale(tmp_path: Path) -> None:
    config = ConsoleConfig(data_dir=tmp_path)
    db = open_db(config.db_path)
    SessionStore(db).put_record("s1", "{}")
    db.close()
    app = create_app(config)

    async with app.router.lifespan_context(app):
        assert app.state.sessions.record("s1") == ("{}", True)
