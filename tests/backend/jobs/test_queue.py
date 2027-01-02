"""The jobs contract over the real engine: claim, groups, leases, cancel, prune."""

import threading
import uuid
from collections.abc import Collection
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.database import db_now, new_session
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.jobs.queue import claim_job
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    Job,
    MessageStatus,
    NetworkSourceVerdict,
    SourceOrigin,
    VerdictKind,
)
from pypsa_app.backend.settings import JOB_KINDS, JobKind
from tests.support.agent_monitors import add_session
from tests.support.users import add_project, add_user

WORKER = uuid.uuid4()
OTHER = uuid.uuid4()
LEASE = queue.LEASE["run"]


def _enqueue(
    db: Session, kind: JobKind = "run", group: str | None = None, age: int = 0
) -> Job:
    job = queue.enqueue(db, kind, uuid.uuid4(), group_key=group)
    db.flush()
    db.execute(
        update(Job)
        .where(Job.id == job.id)
        .values(created_at=db_now(timedelta(seconds=-age)))
    )
    db.commit()
    return job


def _claim(db: Session, who: uuid.UUID = WORKER, kinds: Collection[JobKind] = ("run",)):
    return claim_job(db, kinds=kinds, claimed_by=who)


def _expire(db: Session, job_id: uuid.UUID) -> None:
    db.execute(
        update(Job)
        .where(Job.id == job_id)
        .values(lease_until=db_now(-timedelta(seconds=1)))
    )
    db.commit()


def test_claim_takes_oldest_due_row_of_listed_kind(engine_db) -> None:
    _enqueue(engine_db, "reconcile", age=500)
    newer = _enqueue(engine_db, age=10)
    oldest = _enqueue(engine_db, age=100)
    first = _claim(engine_db)
    assert first is not None
    assert first.id == oldest.id
    assert first.claimed_by == WORKER
    assert first.attempts == 1
    assert first.lease_until is not None
    second = _claim(engine_db)
    assert second is not None
    assert second.id == newer.id
    assert _claim(engine_db) is None
    assert _claim(engine_db, kinds=("reconcile",)) is not None


def test_the_lease_table_covers_every_job_kind() -> None:
    assert set(queue.LEASE) == set(JOB_KINDS)


def test_a_delayed_enqueue_is_not_claimable_before_it_is_due(engine_db) -> None:
    job = queue.enqueue(
        engine_db,
        "run",
        uuid.uuid4(),
        group_key=None,
        delay=timedelta(minutes=5),
    )
    engine_db.commit()
    assert _claim(engine_db) is None
    engine_db.execute(
        update(Job).where(Job.id == job.id).values(run_after=db_now(-timedelta(1)))
    )
    engine_db.commit()
    assert _claim(engine_db) is not None


_LEASES = {**dict.fromkeys(JOB_KINDS, 60), "turn": 30, "wake": 30}


def test_a_claim_takes_every_listed_kind_and_leases_it_for_its_duration(
    engine_db,
) -> None:
    for kind in JOB_KINDS:
        _enqueue(engine_db, kind)

    claimed = [_claim(engine_db, kinds=JOB_KINDS) for _ in JOB_KINDS]

    assert _claim(engine_db, kinds=JOB_KINDS) is None
    now = engine_db.scalar(select(db_now()))
    left = {job.kind: (job.lease_until - now).total_seconds() for job in claimed}
    assert left == pytest.approx(_LEASES, abs=5)


def test_claim_leaves_excluded_ids_out_of_the_candidates(engine_db) -> None:
    lapsed = _enqueue(engine_db, age=100)
    other = _enqueue(engine_db, age=10)
    assert _claim(engine_db).id == lapsed.id
    _expire(engine_db, lapsed.id)
    again = claim_job(engine_db, kinds=("run",), claimed_by=WORKER, exclude=[lapsed.id])
    assert again is not None
    assert again.id == other.id
    assert (
        claim_job(engine_db, kinds=("run",), claimed_by=WORKER, exclude=[lapsed.id])
        is None
    )
    assert _claim(engine_db).id == lapsed.id


def test_held_group_excludes_siblings_until_done(engine_db) -> None:
    first = _enqueue(engine_db, group="g", age=10)
    sibling = _enqueue(engine_db, group="g", age=5)
    free = _enqueue(engine_db, group=None, age=1)
    assert _claim(engine_db).id == first.id
    assert _claim(engine_db).id == free.id
    assert _claim(engine_db) is None
    assert queue.mark_done(engine_db, "run", first.ref_id)
    engine_db.commit()
    assert _claim(engine_db).id == sibling.id


def test_expired_lease_is_reclaimed_and_group_stays_excluded(engine_db) -> None:
    held = _enqueue(engine_db, group="g", age=10)
    _enqueue(engine_db, group="g", age=5)
    assert _claim(engine_db).id == held.id
    assert _claim(engine_db, OTHER) is None
    _expire(engine_db, held.id)
    again = _claim(engine_db, OTHER)
    assert again is not None
    assert again.id == held.id
    assert again.claimed_by == OTHER
    assert again.attempts == 2
    assert _claim(engine_db) is None


def test_release_makes_row_claimable_at_once(engine_db) -> None:
    job = _enqueue(engine_db)
    assert _claim(engine_db).id == job.id
    assert _claim(engine_db, OTHER) is None
    assert queue.release(engine_db, [job.id], OTHER) == 0
    assert queue.release(engine_db, [job.id], WORKER) == 1
    assert _claim(engine_db, OTHER).id == job.id


@pytest.mark.parametrize(
    ("release_kwargs", "attempts"),
    [({"handover": True}, 1), ({}, 2)],
    ids=["handover-gives-the-attempt-back", "plain-keeps-it-counted"],
)
def test_a_release_hands_back_the_attempt_only_for_a_handover(
    engine_db, release_kwargs, attempts
) -> None:
    job = _enqueue(engine_db)
    assert _claim(engine_db).attempts == 1
    assert queue.release(engine_db, [job.id], WORKER, **release_kwargs) == 1
    assert _claim(engine_db, OTHER).attempts == attempts


def test_a_handover_release_never_takes_attempts_below_zero(engine_db) -> None:
    job = _enqueue(engine_db)
    assert queue.release(engine_db, [job.id], WORKER, handover=True) == 0
    engine_db.execute(
        update(Job).where(Job.id == job.id).values(claimed_by=WORKER, attempts=0)
    )
    engine_db.commit()
    assert queue.release(engine_db, [job.id], WORKER, handover=True) == 1
    assert engine_db.scalar(select(Job.attempts).where(Job.id == job.id)) == 0


def test_claim_refuses_a_session_with_a_transaction_begun(engine_db) -> None:
    if engine_db.get_bind().dialect.name != "sqlite":
        pytest.skip("only SQLite takes the write lock itself")
    _enqueue(engine_db)
    engine_db.execute(select(1))
    with pytest.raises(RuntimeError, match="no transaction begun"):
        _claim(engine_db)
    engine_db.rollback()


def test_the_claimed_row_reads_without_beginning_a_transaction(engine_db) -> None:
    _enqueue(engine_db)
    job = _claim(engine_db)
    assert job is not None
    assert (job.kind, job.attempts) == ("run", 1)
    assert not engine_db.in_transaction()


def test_renew_returns_cancel_flag_and_none_when_lost(engine_db) -> None:
    job = _enqueue(engine_db)
    _claim(engine_db)
    assert queue.renew(engine_db, job.id, WORKER, LEASE) is False
    queue.request_cancel(engine_db, "run", job.ref_id)
    engine_db.commit()
    assert queue.renew(engine_db, job.id, WORKER, LEASE) is True
    assert queue.renew(engine_db, job.id, OTHER, LEASE) is None
    _expire(engine_db, job.id)
    assert queue.renew(engine_db, job.id, WORKER, LEASE) is None
    assert _claim(engine_db, OTHER).id == job.id
    assert queue.renew(engine_db, job.id, WORKER, LEASE) is None
    queue.mark_done(engine_db, "run", job.ref_id)
    engine_db.commit()
    assert queue.renew(engine_db, job.id, OTHER, LEASE) is None


def test_reclaim_reacquires_a_lapsed_lease_only_for_its_holder(engine_db) -> None:
    job = _enqueue(engine_db)
    _claim(engine_db)
    _expire(engine_db, job.id)
    assert queue.renew(engine_db, job.id, WORKER, LEASE) is None
    assert queue.reclaim(engine_db, job.id, OTHER, LEASE) is False
    assert queue.reclaim(engine_db, job.id, WORKER, LEASE) is True
    assert queue.renew(engine_db, job.id, WORKER, LEASE) is False
    assert _claim(engine_db, OTHER) is None
    _expire(engine_db, job.id)
    assert _claim(engine_db, OTHER).id == job.id
    assert queue.reclaim(engine_db, job.id, WORKER, LEASE) is False
    queue.mark_done(engine_db, "run", job.ref_id)
    engine_db.commit()
    assert queue.reclaim(engine_db, job.id, OTHER, LEASE) is False


def test_request_cancel_reports_held_only_for_live_lease(engine_db) -> None:
    assert queue.request_cancel(engine_db, "run", uuid.uuid4()) == (False, False)
    job = _enqueue(engine_db)
    assert queue.request_cancel(engine_db, "run", job.ref_id) == (True, False)
    engine_db.commit()
    _claim(engine_db)
    assert queue.request_cancel(engine_db, "run", job.ref_id) == (True, True)
    engine_db.commit()
    _expire(engine_db, job.id)
    lapsed = queue.request_cancel(engine_db, "run", job.ref_id, reason="budget")
    assert lapsed == (True, False)
    engine_db.commit()
    flagged = queue.open_job(engine_db, "run", job.ref_id)
    assert (flagged.cancel_requested, flagged.cancel_reason) == (True, "budget")
    queue.mark_done(engine_db, "run", job.ref_id)
    engine_db.commit()
    assert queue.open_job(engine_db, "run", job.ref_id) is None
    assert queue.request_cancel(engine_db, "run", job.ref_id) == (False, False)


def test_one_open_row_per_kind_and_ref(engine_db) -> None:
    job = _enqueue(engine_db)
    queue.enqueue(engine_db, "run", job.ref_id, group_key=None)
    with pytest.raises(IntegrityError):
        engine_db.commit()
    engine_db.rollback()
    queue.enqueue(engine_db, "reconcile", job.ref_id, group_key=None)
    engine_db.commit()
    queue.mark_done(engine_db, "run", job.ref_id)
    queue.enqueue(engine_db, "run", job.ref_id, group_key=None)
    engine_db.commit()


def test_concurrent_claimers_never_both_hold_one_group(engine_db) -> None:
    if engine_db.get_bind().dialect.name != "postgresql":
        pytest.skip("two concurrent writers need postgres")
    rounds = 15
    for n in range(rounds):
        _enqueue(engine_db, group=f"g{n}", age=100)
        _enqueue(engine_db, group=f"g{n}", age=50)
    barrier = threading.Barrier(2)

    def claimer(who: uuid.UUID) -> int:
        won = 0
        with new_session() as db:
            barrier.wait()
            for _ in range(rounds):
                if claim_job(db, kinds=("run",), claimed_by=who) is not None:
                    won += 1
        return won

    with ThreadPoolExecutor(2) as pool:
        wins = [
            f.result()
            for f in (pool.submit(claimer, WORKER), pool.submit(claimer, OTHER))
        ]
    held = (
        engine_db.execute(
            select(Job.group_key).where(
                Job.claimed_by.is_not(None), Job.done_at.is_(None)
            )
        )
        .scalars()
        .all()
    )
    assert sum(wins) == len(held) == len(set(held))


# --- turn jobs carry their business row's liveness -----------------


def _turn_row(db: Session, status: MessageStatus, *, session=None) -> AgentMessage:
    if session is None:
        user = add_user(db)
        session = add_session(db, user, add_project(db, user))
    row = AgentMessage(
        session_id=session.id,
        role="assistant",
        parts={"version": 1, "parts": [{"type": "text", "text": "kept"}]},
        status=status,
    )
    db.add(row)
    db.flush()
    queue.enqueue(db, "turn", row.id, group_key=f"session:{session.id}")
    db.commit()
    return row


@pytest.mark.parametrize("second", [MessageStatus.QUEUED, MessageStatus.STREAMING])
def test_one_open_turn_per_session_refuses_a_second_insert(
    engine_db, second: MessageStatus
) -> None:
    first = _turn_row(engine_db, MessageStatus.QUEUED)
    session = engine_db.get(AgentSession, first.session_id)

    with pytest.raises(IntegrityError):
        _turn_row(engine_db, second, session=session)
    engine_db.rollback()


def test_a_wake_waits_for_the_running_turn_of_its_session(engine_db) -> None:
    turn = _enqueue(engine_db, "turn", group="session:s", age=10)
    assert _claim(engine_db, kinds=("turn",)).id == turn.id
    wake = _enqueue(engine_db, "wake", group="session:s", age=5)
    assert _claim(engine_db, OTHER, kinds=("wake",)) is None
    assert queue.mark_done(engine_db, "turn", turn.ref_id)
    engine_db.commit()
    assert _claim(engine_db, OTHER, kinds=("wake",)).id == wake.id


def _row(db: Session, job_id: uuid.UUID) -> Job:
    db.rollback()
    row = db.get(Job, job_id)
    db.expunge(row)
    db.rollback()
    return row


def _in(db: Session, when) -> float:
    seconds = (when - db.scalar(select(db_now()))).total_seconds()
    db.rollback()
    return seconds


@pytest.mark.parametrize("kind", ["publish", "run"])
def test_backoff_doubles_from_thirty_seconds_and_caps_at_ten_minutes(kind) -> None:
    steps = [(1, 30), (2, 60), (3, 120), (5, 480), (6, 600), (12, 600)]
    # Counts whose doubling overflows a timedelta without the cap.
    steps += [(43, 600), (10_000, 600)]
    for attempts, base in steps:
        for _ in range(50):
            wait = queue.backoff(kind, attempts).total_seconds()
            assert base * 0.9 <= wait <= base * 1.1


def test_fail_frees_the_claim_and_holds_the_job_back_by_its_backoff(engine_db) -> None:
    _enqueue(engine_db)
    claimed = _claim(engine_db)

    assert queue.fail(engine_db, claimed.id, WORKER)

    row = _row(engine_db, claimed.id)
    assert (row.claimed_by, row.attempts, row.done_at) == (None, 1, None)
    assert 25 < _in(engine_db, row.run_after) <= 34
    assert _claim(engine_db, OTHER) is None


def test_fail_wait_replaces_the_backoff(engine_db) -> None:
    _enqueue(engine_db, "email")
    claimed = _claim(engine_db, kinds=("email",))

    assert queue.fail(engine_db, claimed.id, WORKER, wait=timedelta(seconds=120))

    row = _row(engine_db, claimed.id)
    assert 115 < _in(engine_db, row.run_after) <= 121


def test_fail_by_another_instance_changes_nothing(engine_db) -> None:
    _enqueue(engine_db)
    claimed = _claim(engine_db)

    assert not queue.fail(engine_db, claimed.id, OTHER)

    row = _row(engine_db, claimed.id)
    assert (row.claimed_by, row.run_after) == (WORKER, None)


def test_snooze_waits_one_lease_and_gives_the_attempt_back(engine_db) -> None:
    _enqueue(engine_db)
    claimed = _claim(engine_db)

    assert queue.snooze(engine_db, claimed.id, WORKER)

    row = _row(engine_db, claimed.id)
    assert (row.claimed_by, row.attempts) == (None, 0)
    lease = LEASE.total_seconds()
    assert lease - 5 < _in(engine_db, row.run_after) <= lease
    assert _claim(engine_db, OTHER) is None


def test_enqueue_of_an_open_unclaimed_job_wakes_it_instead_of_inserting(
    engine_db,
) -> None:
    job = _enqueue(engine_db)
    _claim(engine_db)
    queue.fail(engine_db, job.id, WORKER)
    assert _in(engine_db, _row(engine_db, job.id).run_after) > 20

    again = queue.enqueue(engine_db, "run", job.ref_id, group_key=None, wake=True)
    engine_db.commit()

    assert again.id == job.id
    assert _in(engine_db, _row(engine_db, job.id).run_after) <= 0
    assert engine_db.scalar(select(func.count(Job.id))) == 1
    engine_db.rollback()
    assert _claim(engine_db, OTHER) is not None


def test_wake_of_a_claimed_open_job_is_kept_when_the_claim_steps_aside(
    engine_db,
) -> None:
    job = _enqueue(engine_db)
    claimed = _claim(engine_db)

    queue.enqueue(engine_db, "run", job.ref_id, group_key=None, wake=True)
    engine_db.commit()
    assert _in(engine_db, _row(engine_db, job.id).run_after) <= 0

    assert queue.snooze(engine_db, claimed.id, WORKER)
    assert _in(engine_db, _row(engine_db, job.id).run_after) <= 0
    assert _claim(engine_db, OTHER) is not None
    assert _row(engine_db, job.id).run_after is None


def test_a_run_waits_for_its_groups_proposal_until_that_is_done(engine_db) -> None:
    run = _enqueue(engine_db, "run", group="g", age=10)
    delivery = _enqueue(engine_db, "delivery", group="g", age=1)

    def hold_back(by: timedelta) -> None:
        engine_db.execute(
            update(Job).where(Job.id == delivery.id).values(run_after=db_now(by))
        )
        engine_db.commit()

    hold_back(timedelta(minutes=5))  # in its backoff
    assert _claim(engine_db, kinds=("run", "delivery")) is None
    hold_back(timedelta(seconds=-1))
    assert _claim(engine_db, kinds=("run", "delivery")).id == delivery.id
    assert queue.mark_done(engine_db, "delivery", delivery.ref_id)
    engine_db.commit()
    assert _claim(engine_db, kinds=("run", "delivery")).id == run.id


def test_a_run_of_another_group_or_none_ignores_a_delivery(engine_db) -> None:
    _enqueue(engine_db, "delivery", group="g", age=10)
    other = _enqueue(engine_db, "run", group="h", age=5)
    free = _enqueue(engine_db, "run", group=None, age=1)
    first = _claim(engine_db, kinds=("run",))
    second = _claim(engine_db, kinds=("run",))
    assert first is not None
    assert second is not None
    assert {first.id, second.id} == {other.id, free.id}


def test_a_reconcile_job_with_an_asked_network_is_claimed_first(engine_db) -> None:
    older = _enqueue(engine_db, "reconcile", age=100)
    project = add_project(engine_db, add_user(engine_db))
    asked = queue.enqueue(engine_db, "reconcile", project.id, group_key=None)
    engine_db.add(
        NetworkSourceVerdict(
            project_id=project.id,
            path="z.nc",
            size=1,
            mtime_ns=1,
            kind=VerdictKind.FAILED,
            transient=True,
            attempts=0,
            origin=SourceOrigin.CONVERTED,
        )
    )
    engine_db.commit()

    first = _claim(engine_db, kinds=("reconcile",))
    second = _claim(engine_db, kinds=("reconcile",))

    assert first is not None
    assert second is not None
    assert (first.id, second.id) == (asked.id, older.id)
