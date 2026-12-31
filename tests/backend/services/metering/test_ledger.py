"""The usage ledger, append-only rows, idempotent samples, balance and usage queries."""

import logging
import threading
import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    LedgerEntry,
    LedgerKind,
    Meter,
    utcnow,
)
from pypsa_app.backend.services.metering.ledger import (
    balance,
    record_sample,
    record_usage,
    run_cost,
    run_costs,
    session_cost,
    usage,
)
from pypsa_app.backend.settings import current
from tests.support.users import add_project, add_user
from tests.support.worlds import *  # noqa: F403


def _usage(db: Session, user, project=None, **kw):
    args = {
        "user_id": user.id,
        "project_id": project.id if project else None,
        "meter": Meter.LLM,
        "resource": "m1",
        "unit": "token",
        "quantity": Decimal(1000),
        "unit_price": Decimal("2.5"),
        "source_kind": "message",
        "source_id": "m",
    }
    row = record_usage(db, **(args | kw))
    db.commit()
    return row


def test_usage_row_round_trips_with_amount(db: Session) -> None:
    user = add_user(db)
    row = _usage(db, user, detail={"input": 1})
    got = db.scalars(select(LedgerEntry)).one()
    assert got.id == row.id
    assert got.kind == LedgerKind.USAGE
    assert got.amount == -2500
    assert got.quantity == Decimal(1000)
    assert got.detail == {"input": 1}
    assert got.created_at is not None


def test_zero_quantity_writes_nothing(db: Session) -> None:
    assert _usage(db, add_user(db), quantity=Decimal(0)) is None
    assert db.scalars(select(LedgerEntry)).all() == []


def _sample(db: Session, user, quantity, watermark, *, commit=True):
    row = record_sample(
        db,
        user_id=user.id,
        project_id=None,
        meter=Meter.COMPUTE,
        resource="slurm",
        unit="core_second",
        unit_price=Decimal(2),
        source_kind="run",
        source_id="r1",
        source_part="job1",
        quantity=Decimal(quantity),
        watermark=Decimal(watermark),
    )
    if commit:
        db.commit()
    return row


def test_samples_write_deltas_above_the_watermark(db: Session) -> None:
    user = add_user(db)
    first = _sample(db, user, 100, 10)
    assert _sample(db, user, 100, 10) is None
    third = _sample(db, user, 250, 25)
    assert first.quantity == 100
    assert third.quantity == 150
    rows = db.scalars(select(LedgerEntry)).all()
    assert len(rows) == 2
    assert sum(r.quantity for r in rows) == 250
    assert third.amount == -300
    assert _sample(db, user, 300, 20) is None


def test_a_decreasing_sample_writes_nothing_and_a_later_one_recovers(
    db: Session,
) -> None:
    user = add_user(db)
    _sample(db, user, 100, 10)
    before = balance(db, user.id)
    assert _sample(db, user, 40, 20) is None
    assert balance(db, user.id) == before
    assert len(db.scalars(select(LedgerEntry)).all()) == 1
    later = _sample(db, user, 130, 30)
    assert later.quantity == 30


def test_a_concurrent_sample_waits_for_the_open_one_and_writes_only_its_delta(
    db: Session,
) -> None:
    """A stop job and an adopter metering one run must not both bill one stretch."""
    if db.get_bind().dialect.name != "postgresql":
        pytest.skip("SQLite has a single writer")
    user = add_user(db)
    with new_session() as first, new_session() as second:
        _sample(first, user, 100, 10, commit=False)
        written = threading.Event()

        def other_owner() -> None:
            _sample(second, user, 250, 25)
            written.set()

        thread = threading.Thread(target=other_owner)
        thread.start()
        assert not written.wait(0.5)
        first.commit()
        thread.join(10)
        assert written.is_set()
    rows = db.scalars(select(LedgerEntry).order_by(LedgerEntry.watermark)).all()
    assert [r.quantity for r in rows] == [100, 150]


def test_balance_sums_grants_and_usage(db: Session) -> None:
    user = add_user(db)
    other = add_user(db)
    db.add(LedgerEntry(user_id=user.id, kind=LedgerKind.GRANT, amount=10_000))
    db.add(LedgerEntry(user_id=other.id, kind=LedgerKind.GRANT, amount=7))
    db.commit()
    _usage(db, user)
    assert balance(db, user.id) == 7_500
    assert balance(db, add_user(db).id) == 0


def test_usage_filters_by_user_project_meter_and_window(db: Session) -> None:
    a, b = add_user(db), add_user(db)
    project = add_project(db, a)
    old = _usage(db, a, project)
    old.created_at = utcnow() - timedelta(days=10)
    _usage(db, a, project)
    _usage(db, a, None, meter=Meter.EXEC, resource="run", unit="core_second")
    _usage(db, b, None)
    db.add(LedgerEntry(user_id=a.id, kind=LedgerKind.GRANT, amount=5))
    db.commit()

    assert sum(t.amount for t in usage(db)) == -4 * 2500
    assert [t.quantity for t in usage(db, user_id=b.id)] == [Decimal(1000)]
    by_project = usage(db, project_id=project.id)
    assert len(by_project) == 1
    assert by_project[0].quantity == 2000
    assert by_project[0].amount == -5000
    assert [t.meter for t in usage(db, user_id=a.id, meter=Meter.EXEC)] == [Meter.EXEC]
    now = utcnow()
    recent = usage(db, project_id=project.id, since=now - timedelta(days=1))
    assert recent[0].quantity == 1000
    assert usage(db, project_id=project.id, until=old.created_at) == []
    assert usage(db, project_id=project.id, since=old.created_at)[0].quantity == 2000


def _session_with_messages(db: Session, user, n: int):
    project = add_project(db, user)
    session = AgentSession(user_id=user.id, name="s", project_id=project.id)
    db.add(session)
    db.flush()
    messages = [
        AgentMessage(session_id=session.id, role="assistant", parts={})
        for _ in range(n)
    ]
    db.add_all(messages)
    db.commit()
    return session, messages


def test_session_cost_sums_its_messages_only(db: Session) -> None:
    user = add_user(db)
    session, (m1, m2) = _session_with_messages(db, user, 2)
    _, (other,) = _session_with_messages(db, user, 1)
    _usage(db, user, source_id=str(m1.id))
    _usage(db, user, source_id=str(m2.id), resource="m2")
    _usage(db, user, source_id=str(other.id))
    cost = session_cost(db, session.id)
    assert cost.amount == 5000
    assert cost.currency == current().billing.currency
    assert cost.unpriced == []


def test_session_cost_lists_zero_priced_models(db: Session) -> None:
    user = add_user(db)
    session, (m1,) = _session_with_messages(db, user, 1)
    _usage(db, user, source_id=str(m1.id), resource="free-b", unit_price=Decimal(0))
    _usage(db, user, source_id=str(m1.id), resource="free-a", unit_price=Decimal(0))
    _usage(db, user, source_id=str(m1.id))
    assert session_cost(db, session.id).unpriced == ["free-a", "free-b"]


def test_session_cost_ignores_exec_rows_and_their_zero_price(db: Session) -> None:
    user = add_user(db)
    session, (m1,) = _session_with_messages(db, user, 1)
    _usage(
        db,
        user,
        meter=Meter.EXEC,
        resource="exec-host",
        unit="second",
        unit_price=Decimal(0),
        source_id=str(m1.id),
    )
    cost = session_cost(db, session.id)
    assert cost.amount == 0
    assert cost.unpriced == []


def _run_row(db: Session, user, run_id: str, **kw):
    args = {
        "meter": Meter.COMPUTE,
        "resource": "slurm",
        "unit": "core_second",
        "quantity": Decimal(100),
        "unit_price": Decimal(2),
        "source_kind": "run",
        "source_id": run_id,
    }
    return _usage(db, user, **(args | kw))


def test_run_cost_sums_compute_and_exec_rows(db: Session) -> None:
    user = add_user(db)
    _run_row(db, user, "r1")
    _run_row(db, user, "r1", meter=Meter.EXEC, resource="exec-host")
    _run_row(db, user, "r2")
    _usage(db, user, source_id="r1")
    cost = run_cost(db, "r1")
    assert cost.amount == 400
    assert cost.currency == current().billing.currency
    assert cost.unpriced == []


def test_run_cost_lists_a_zero_rate_backend_not_a_zero_exec_host(db: Session) -> None:
    user = add_user(db)
    _run_row(db, user, "r1", resource="slurm", unit_price=Decimal(0))
    _run_row(
        db, user, "r1", meter=Meter.EXEC, resource="exec-host", unit_price=Decimal(0)
    )
    assert run_cost(db, "r1").unpriced == ["slurm"]


def test_run_costs_matches_run_cost_for_each_run(db: Session) -> None:
    user = add_user(db)
    a, b, bare = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    _run_row(db, user, str(a), resource="slurm", unit_price=Decimal(0))
    _run_row(db, user, str(a), meter=Meter.EXEC, resource="exec-host")
    _run_row(db, user, str(b))
    costs = run_costs(db, [a, b, bare])
    assert costs == {i: run_cost(db, i) for i in (a, b, bare)}
    assert costs[bare].amount == 0
    assert costs[a].unpriced == ["slurm"]


def test_cost_without_rows_is_zero(db: Session) -> None:
    session, _ = _session_with_messages(db, add_user(db), 1)
    for cost in (session_cost(db, session.id), run_cost(db, "none")):
        assert cost.amount == 0
        assert cost.unpriced == []


def _deleted_project_id(db: Session, user) -> uuid.UUID:
    project = add_project(db, user)
    project_id = project.id
    db.delete(project)
    db.commit()
    return project_id


def test_usage_of_a_deleted_project_charges_the_user(db: Session) -> None:
    user = add_user(db)
    project_id = _deleted_project_id(db, user)
    _usage(db, user, project_id=project_id)
    got = db.scalars(select(LedgerEntry)).one()
    assert (got.user_id, got.project_id) == (user.id, None)
    assert (got.quantity, got.amount) == (1000, -2500)


def test_usage_write_is_left_to_the_callers_commit(db: Session) -> None:
    user = add_user(db)
    record_usage(
        db,
        user_id=user.id,
        project_id=None,
        meter=Meter.LLM,
        resource="m1",
        unit="token",
        quantity=Decimal(1),
        unit_price=Decimal(1),
        source_kind="message",
        source_id="m",
    )
    db.rollback()
    assert db.scalars(select(LedgerEntry)).all() == []


def test_a_refused_sample_writes_nothing_and_logs_the_run(
    db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    row = record_sample(
        db,
        user_id=uuid.uuid4(),
        project_id=None,
        meter=Meter.COMPUTE,
        resource="slurm",
        unit="core_second",
        unit_price=Decimal(2),
        source_kind="run",
        source_id="r-refused",
        source_part="job1",
        quantity=Decimal(1),
        watermark=Decimal(1),
    )
    assert row is None
    assert db.scalars(select(LedgerEntry)).all() == []
    (record,) = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert "r-refused" in record.getMessage()
    assert "job1" in record.getMessage()
    assert record.exc_info


@pytest.mark.parametrize("project", ["none", "existing", "deleted"])
def test_usage_of_an_unknown_user_raises(db: Session, project: str) -> None:
    owner = add_user(db)
    project_id = {
        "none": lambda: None,
        "existing": lambda: add_project(db, owner).id,
        "deleted": lambda: _deleted_project_id(db, owner),
    }[project]()
    with pytest.raises(IntegrityError):
        _usage(db, owner, user_id=uuid.uuid4(), project_id=project_id)
