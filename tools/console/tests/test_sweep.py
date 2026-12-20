"""Tests for the retention sweep."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from console.api.sweep import run_once
from console.client import AppClient, TokenTotals
from console.config import ConsoleConfig
from console.evals.outcome import Outcome
from console.store.batches import BatchStore
from console.store.db import Database, open_db
from console.store.feedback import FeedbackStore
from console.store.reports import FeedbackIn
from console.store.schedules import ScheduleStore, Settings
from console.store.sessions import SessionStore
from console.store.spans import SpanRecord, SpanStore
from tests.fake_app import FakeApp

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator

import pytest

from console.evals.records import record, trial_rows

_DAY_NS = 86_400 * 10**9
_SERVICE = "pypsa-app-prod"


def _span(
    span_id: str,
    session_id: str | None,
    *,
    trace_id: str | None = None,
    name: str = "turn",
    end_ns: int | None = None,
    service: str | None = _SERVICE,
) -> SpanRecord:
    end = end_ns if end_ns is not None else time.time_ns()
    attributes = (
        {"pypsa_app.session_id": session_id, "pypsa_app.message_id": f"m-{span_id}"}
        if name == "turn" and session_id
        else {}
    )
    return SpanRecord(
        span_id=span_id,
        trace_id=trace_id or f"t-{span_id}",
        parent_span_id=None,
        name=name,
        kind=1,
        status_code=0,
        status_message=None,
        start_ns=end - 1,
        end_ns=end,
        attributes=attributes,
        resource={"service.name": service} if service else {},
        scope=None,
        session_id=None,
        message_id=None,
    )


@pytest.fixture
def db() -> Iterator[Database]:
    database = open_db(Path(":memory:"))
    yield database
    database.close()


@pytest.fixture
def store(db: Database) -> SpanStore:
    return SpanStore(db)


@pytest.fixture
def sessions(db: Database) -> SessionStore:
    return SessionStore(db)


@pytest.fixture
def batches(db: Database) -> BatchStore:
    return BatchStore(db)


@pytest.fixture
def schedules(db: Database) -> ScheduleStore:
    return ScheduleStore(db)


@dataclass
class Sweeper:
    """One sweep pass over the shared stores."""

    store: SpanStore
    batches: BatchStore
    schedules: ScheduleStore
    client: AppClient
    fake: FakeApp
    config: ConsoleConfig
    sessions: SessionStore

    def keep_days(self, days: int | None) -> None:
        self.schedules.put_settings(
            Settings(retention_days=days), self.config.priced_models()
        )

    async def run(self, now: datetime | None = None) -> None:
        await run_once(
            self.store,
            self.batches,
            self.schedules,
            self.client,
            self.config,
            self.sessions,
            now=now,
        )


@pytest.fixture
def sweeper(
    store: SpanStore,
    batches: BatchStore,
    schedules: ScheduleStore,
    client_and_fake: tuple[AppClient, FakeApp],
    sessions: SessionStore,
) -> Sweeper:
    client, fake = client_and_fake
    return Sweeper(store, batches, schedules, client, fake, ConsoleConfig(), sessions)


@pytest.fixture
async def client_and_fake() -> AsyncIterator[tuple[AppClient, FakeApp]]:
    fake = FakeApp()
    async with AppClient(ConsoleConfig(), transport=fake.transport) as client:
        yield client, fake


def test_delete_older_than_returns_session_ids_and_keeps_newer(
    store: SpanStore,
) -> None:
    now = time.time_ns()
    store.ingest(
        [
            _span("old", "s-old", end_ns=now - 10 * _DAY_NS),
            _span("new", "s-new", end_ns=now),
        ]
    )

    deleted = store.delete_older_than(now - 5 * _DAY_NS)

    assert deleted == ["s-old"]
    assert store.session_ids() == ["s-new"]


async def test_the_stored_retention_days_set_the_span_cutoff(
    sweeper: Sweeper,
) -> None:
    now = time.time_ns()
    sweeper.store.ingest(
        [_span("old", "s-old", end_ns=now - 10 * _DAY_NS), _span("new", "s-new")]
    )
    sweeper.keep_days(5)

    await sweeper.run()

    assert sweeper.store.session_ids() == ["s-new"]


async def test_the_sweep_marks_partly_swept_sessions_stale(sweeper: Sweeper) -> None:
    now = time.time_ns()
    sweeper.store.ingest(
        [
            _span("old", "s-mixed", end_ns=now - 10 * _DAY_NS),
            _span("kept", "s-mixed"),
            _span("new", "s-new"),
        ]
    )
    sweeper.sessions.put_record("s-mixed", "{}")
    sweeper.sessions.put_record("s-new", "{}")
    sweeper.keep_days(5)

    await sweeper.run()

    assert sweeper.sessions.record("s-mixed") == ("{}", True)
    assert sweeper.sessions.record("s-new") == ("{}", False)


async def test_the_sweep_deletes_the_records_of_fully_swept_sessions(
    sweeper: Sweeper,
) -> None:
    # A record holds content (names, "other" answers) the spans carried.
    now = time.time_ns()
    sweeper.store.ingest([_span("old", "s-old", end_ns=now - 10 * _DAY_NS)])
    sweeper.sessions.put_record("s-old", '{"answers": ["secret"]}')
    sweeper.keep_days(5)

    await sweeper.run()

    assert sweeper.sessions.record("s-old") is None


async def test_the_sweep_reads_the_setting_on_each_pass(sweeper: Sweeper) -> None:
    now = time.time_ns()
    sweeper.store.ingest(
        [
            _span("a", "s-12d", end_ns=now - 12 * _DAY_NS),
            _span("b", "s-3d", end_ns=now - 3 * _DAY_NS),
        ]
    )

    sweeper.keep_days(20)
    await sweeper.run()
    assert sorted(sweeper.store.session_ids()) == ["s-12d", "s-3d"]

    sweeper.keep_days(5)
    await sweeper.run()
    assert sweeper.store.session_ids() == ["s-3d"]


async def test_no_retention_setting_keeps_everything(sweeper: Sweeper) -> None:
    sweeper.store.ingest([_span("old", "s-old", end_ns=time.time_ns() - 400 * _DAY_NS)])
    project_id, session_id = _interview(
        sweeper.batches, sweeper.fake, "old", age_days=400
    )

    await sweeper.run(now=_NOW)

    assert sweeper.store.session_ids() == ["s-old"]
    assert project_id in sweeper.fake.projects
    assert session_id in sweeper.fake.sessions


async def test_the_sweep_no_longer_mirrors_sessions_deleted_in_the_app(
    sweeper: Sweeper,
) -> None:
    sweeper.store.ingest([_span("a", "gone-session")])
    sweeper.keep_days(30)

    await sweeper.run()

    assert sweeper.store.session_ids() == ["gone-session"]


_NOW = datetime(2026, 3, 1, tzinfo=UTC)


def _interview(
    batches: BatchStore,
    fake: FakeApp,
    name: str,
    *,
    age_days: int,
    reused: bool = False,
) -> tuple[UUID, UUID]:
    project_id, session_id = uuid4(), uuid4()
    fake.projects.add(project_id)
    fake.project_records[project_id] = {"id": str(project_id), "name": name}
    fake.sessions.add(session_id)
    fake.session_records[session_id] = {"id": str(session_id)}
    outcome = Outcome.model_validate(
        {
            "name": name,
            "batch": "b1",
            "kind": "concept",
            "key": name,
            "assistant_models": {"chat": "m"},
            "session_id": session_id,
            "project_id": project_id,
            "status": "complete",
            "passed": True,
            "error": None,
            "turns_used": 1,
            "wall_seconds": 1.0,
            "tokens": TokenTotals(input=1, output=1),
            "sim_tokens": TokenTotals(input=1, output=1),
        }
    )
    record(batches, "b1", outcome, name, 0, at=_NOW - timedelta(days=age_days))
    if reused:
        [row] = [r for r in trial_rows(batches, "b1") if r.interview == name]
        batches.record_reused("b2", f"{name}-reuse", row)
    return project_id, session_id


async def test_eval_sweep_deletes_expired_interviews_only(sweeper: Sweeper) -> None:
    fake = sweeper.fake
    old_p, old_s = _interview(sweeper.batches, fake, "old", age_days=10)
    new_p, new_s = _interview(sweeper.batches, fake, "new", age_days=1)
    stranger = uuid4()
    fake.projects.add(stranger)
    fake.project_records[stranger] = {"id": str(stranger), "name": "old"}
    sweeper.keep_days(5)

    await sweeper.run(now=_NOW)

    assert old_p not in fake.projects
    assert old_s not in fake.sessions
    assert {new_p, stranger} <= fake.projects
    assert new_s in fake.sessions
    assert [r.interview for r in sweeper.batches.expired_interviews(_NOW)] == ["new"]


async def test_verdict_rows_survive_the_sweep(sweeper: Sweeper) -> None:
    _interview(sweeper.batches, sweeper.fake, "old", age_days=10)
    sweeper.keep_days(5)
    before = trial_rows(sweeper.batches, "b1")

    await sweeper.run(now=_NOW)

    assert trial_rows(sweeper.batches, "b1") == before
    [row] = before
    assert (row.status, row.passed) == ("complete", True)
    assert sweeper.batches.expired_interviews(_NOW) == []


async def test_eval_sweep_skips_reused_rows(sweeper: Sweeper) -> None:
    _interview(sweeper.batches, sweeper.fake, "old", age_days=10, reused=True)
    sweeper.keep_days(5)

    await sweeper.run(now=_NOW)

    deletes = [call for call in sweeper.fake.calls if call[0] == "DELETE"]
    assert len(deletes) == 2
    assert sweeper.batches.expired_interviews(_NOW) == []


async def test_eval_sweep_does_nothing_without_admin(sweeper: Sweeper) -> None:
    fake = sweeper.fake
    project_id, session_id = _interview(sweeper.batches, fake, "old", age_days=10)
    sweeper.keep_days(5)

    fake.admin = False
    await sweeper.run(now=_NOW)

    assert project_id in fake.projects
    assert session_id in fake.sessions


async def test_eval_sweep_failure_keeps_the_row_for_next_time(
    sweeper: Sweeper,
) -> None:
    fake = sweeper.fake
    project_id, session_id = _interview(sweeper.batches, fake, "old", age_days=10)
    fake.delete_status = 500
    sweeper.keep_days(5)

    await sweeper.run(now=_NOW)
    assert len(sweeper.batches.expired_interviews(_NOW)) == 1

    fake.delete_status = None
    await sweeper.run(now=_NOW)
    assert sweeper.batches.expired_interviews(_NOW) == []
    assert project_id not in fake.projects
    assert session_id not in fake.sessions


async def test_eval_sweep_logs_a_cold_client_in(
    batches: BatchStore,
    schedules: ScheduleStore,
    store: SpanStore,
    sessions: SessionStore,
) -> None:
    fake = FakeApp()
    fake.require_auth = True
    project_id, session_id = _interview(batches, fake, "old", age_days=10)
    config = ConsoleConfig(
        app_user="alice", app_email="alice@example.com", app_password="secret"
    )
    schedules.put_settings(Settings(retention_days=5), config.priced_models())
    async with AppClient(config, transport=fake.transport) as client:
        await run_once(store, batches, schedules, client, config, sessions, now=_NOW)

    assert project_id not in fake.projects
    assert session_id not in fake.sessions
    assert batches.expired_interviews(_NOW) == []


async def test_sweep_leaves_feedback_rows_and_images_in_place(
    tmp_path: Path, db: Database, sweeper: Sweeper
) -> None:
    feedback = FeedbackStore(db, tmp_path / "feedback")
    gone = str(uuid4())
    sweeper.store.ingest([_span("a", gone, end_ns=time.time_ns() - 400 * _DAY_NS)])
    report = FeedbackIn.model_validate(
        {
            "kind": "bug",
            "comment": "broken",
            "context": {
                "service_name": _SERVICE,
                "mode": "server",
                "app_version": "1",
                "route": "/",
                "user_agent": "ua",
                "session_id": gone,
            },
            "images": [{"name": "s", "media_type": "image/png", "data": ""}],
        }
    )
    feedback_id = feedback.add(report, trusted=True, decoded_images=[b"png"])
    sweeper.keep_days(30)

    await sweeper.run()

    assert sweeper.store.session_ids() == []
    assert feedback.get(feedback_id) is not None
    path = feedback.image_path(feedback_id, 0)
    assert path is not None
    assert path.read_bytes() == b"png"
