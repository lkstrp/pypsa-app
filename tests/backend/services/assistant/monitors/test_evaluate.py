"""Arming, evaluating and clearing monitors: the pending set, `_ref_part`
and the frames evaluation publishes."""

from __future__ import annotations

import json
import os
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from tests.backend.services.assistant.monitors.helpers import _monitor

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.assistant.monitors import Listing
    from tests.backend.services.assistant.monitors.helpers import MonitorWorld


from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import (
    AgentMonitor,
    MonitorState,
    Run,
    RunStatus,
)
from pypsa_app.backend.schemas.network import NetworkEntry
from pypsa_app.backend.services.assistant import monitors as monitors_module
from pypsa_app.backend.services.assistant import resume as resume_module
from pypsa_app.backend.services.assistant.monitors import evaluate_armed
from pypsa_app.backend.services.assistant.session_log import (
    MemorySessionLog,
)
from pypsa_app.backend.workdir.tree import resolve_workdir_file
from tests.support.agent import (
    evaluate_monitors,
    session_frames,
)
from tests.support.agent_monitors import (
    add_run,
    add_session,
    add_study_run,
    arm_run,
    fail_job,
)
from tests.support.memory import memory_limit
from tests.support.study import study_for
from tests.support.users import add_project, add_user, editor_access
from tests.support.workdir import put_file


def test_arm_monitor_deadline_is_capped_at_the_ceiling(
    db: Session, monitor_world: MonitorWorld
) -> None:
    ceiling = monitors_module.MONITOR_MAX_TIMEOUT
    monitor = monitors_module.arm_monitor(
        db,
        session=monitor_world.session,
        subject_id=uuid.uuid4(),
        name="baseline",
        message="watching",
        timeout=timedelta(hours=5),
    )

    assert monitor.deadline is not None
    delta = monitor.deadline - monitors_module.utcnow()
    assert delta <= ceiling
    assert delta > ceiling - timedelta(minutes=1)


def test_arm_by_subject_refuses_the_projects_own_id(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    other = add_project(db, user)
    session = add_session(db, user, project)

    for subject_id in (project.id, other.id):
        with pytest.raises(NotFoundError):
            monitors_module.arm_by_subject(
                db,
                access=editor_access(project, user),
                session=session,
                subject_id=subject_id,
                timeout=None,
            )


# --- arm_monitor -------------------------------------------------------------


def _armed(
    db: Session,
    world: MonitorWorld,
    subject_id: uuid.UUID,
    timeout: timedelta | None = None,
) -> AgentMonitor:
    return monitors_module.arm_monitor(
        db,
        session=world.session,
        subject_id=subject_id,
        name="a.yaml",
        message="watching",
        timeout=timeout,
    )


def test_a_run_has_only_the_deadline_it_was_given_capped_at_the_ceiling(
    db: Session, monitor_world: MonitorWorld
) -> None:
    def deadline(timeout: timedelta | None) -> datetime | None:
        run_id = uuid.uuid4()
        return _armed(db, monitor_world, run_id, timeout).deadline

    assert deadline(None) is None
    capped = deadline(timedelta(hours=5))
    assert capped is not None
    delta = capped - monitors_module.utcnow()
    ceiling = monitors_module.MONITOR_MAX_TIMEOUT
    assert ceiling - timedelta(minutes=1) < delta <= ceiling


async def test_a_tick_settles_a_run_monitor_by_its_run(
    db: Session, monitor_world: MonitorWorld
) -> None:
    def watch(status: RunStatus) -> AgentMonitor:
        run = add_run(db, project=monitor_world.project, status=status, exit_code=3)
        return _armed(db, monitor_world, run.id)

    fired = {
        status: watch(status)
        for status in (RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CRASHED)
    }
    cancelled, running = watch(RunStatus.CANCELLED), watch(RunStatus.RUNNING)
    gone = _armed(db, monitor_world, uuid.uuid4())

    await evaluate_monitors(MemorySessionLog())

    db.expire_all()
    for status, monitor in fired.items():
        assert monitor.state == MonitorState.FIRED, status
        assert monitor.outcome["status"] == status.value
        assert monitor.outcome["exit_code"] == 3
        assert monitor.settled_at is not None
    assert cancelled.state == MonitorState.CLEARED
    assert cancelled.outcome == {"status": "CANCELLED"}
    assert gone.state == MonitorState.CLEARED
    assert gone.outcome == {"status": "deleted"}
    assert running.state == MonitorState.ARMED


def test_active_monitors_leave_out_the_delivered_and_the_cleared(
    db: Session, monitor_world: MonitorWorld
) -> None:
    session_id = monitor_world.session.id
    _settled_monitor(db, monitor_world, MonitorState.FIRED, delivered=True)
    _settled_monitor(db, monitor_world, MonitorState.CLEARED)
    assert monitors_module.active_monitors(db, [session_id]) == {}

    fired = _settled_monitor(db, monitor_world, MonitorState.FIRED)
    expired = _settled_monitor(db, monitor_world, MonitorState.EXPIRED)

    active = monitors_module.active_monitors(db, [session_id])[session_id]
    assert [(m.id, m.state, m.settled_at) for m in active] == [
        (fired.id, "fired", fired.settled_at),
        (expired.id, "expired", expired.settled_at),
    ]


# --- active_monitors: pending (settled, undelivered) monitors ---------------


def _settled_monitor(
    db: Session,
    monitor_world: MonitorWorld,
    state: MonitorState,
    *,
    delivered: bool = False,
) -> AgentMonitor:
    run = add_run(db, project=monitor_world.project, status=RunStatus.COMPLETED)
    monitor = monitors_module.arm_monitor(
        db,
        session=monitor_world.session,
        subject_id=run.id,
        name="a.yaml",
        message="watching",
    )
    monitor.state = state
    monitor.settled_at = monitors_module.utcnow()
    if delivered:
        monitor.delivered_message_id = uuid.uuid4()
    db.commit()
    return monitor


def test_ref_part_run_monitor_yields_unchanged_run_ref_shape_in_every_state() -> None:
    cases = [
        (MonitorState.FIRED, {"status": "COMPLETED", "exit_code": 0}),
        (MonitorState.EXPIRED, {"expired": True, "status": "RUNNING"}),
        (MonitorState.CLEARED, {"status": "CANCELLED"}),
    ]
    for state, outcome in cases:
        monitor = _monitor(state=state, outcome=outcome, name="a.yaml")

        part = resume_module._ref_part(monitor)

        assert part == {
            "type": "run-ref",
            "run_id": str(monitor.subject_id),
            "name": "a.yaml",
        }


# --- evaluate_monitors: the log ----------------------------------------------


async def _events(log: MemorySessionLog, session_id: uuid.UUID) -> list[str]:
    return [f.event for f in await session_frames(log, session_id)]


async def test_a_fired_run_publishes_one_monitors_frame_with_the_pending_row(
    db: Session,
    monitor_world: MonitorWorld,
) -> None:
    run = add_run(db, project=monitor_world.project, status=RunStatus.COMPLETED)
    arm_run(db, monitor_world.session, run)
    log = MemorySessionLog()

    await evaluate_monitors(log)

    frames = await session_frames(log, monitor_world.session.id)
    assert [f.event for f in frames] == ["monitors"]
    listed = json.loads(frames[0].data)["monitors"]
    assert [m["state"] for m in listed] == ["fired"]


async def test_a_clear_and_an_expiry_publish(
    db: Session, monitor_world: MonitorWorld
) -> None:
    cleared = monitor_world.session
    run = add_run(db, project=monitor_world.project, status=RunStatus.CANCELLED)
    arm_run(db, cleared, run)
    expired = add_session(db, monitor_world.user, monitor_world.project)
    running = add_run(
        db, project=monitor_world.project, status=RunStatus.RUNNING, exit_code=None
    )
    monitor = arm_run(db, expired, running)
    monitor.deadline = monitors_module.utcnow() - timedelta(seconds=1)
    db.commit()
    log = MemorySessionLog()

    await evaluate_monitors(log)

    assert await _events(log, cleared.id) == ["monitors"]
    assert await _events(log, expired.id) == ["monitors"]


async def test_a_pass_without_a_transition_publishes_nothing(
    db: Session, monitor_world: MonitorWorld
) -> None:
    run = add_run(
        db, project=monitor_world.project, status=RunStatus.RUNNING, exit_code=None
    )
    arm_run(db, monitor_world.session, run)
    log = MemorySessionLog()

    await evaluate_monitors(log)

    assert await _events(log, monitor_world.session.id) == []


async def test_an_early_wake_stamp_alone_publishes_nothing(
    db: Session, monitor_world: MonitorWorld
) -> None:
    run = add_run(
        db, project=monitor_world.project, status=RunStatus.RUNNING, exit_code=None
    )
    monitor = arm_run(db, monitor_world.session, run)
    fail_job(db, run)
    log = MemorySessionLog()

    await evaluate_monitors(log)

    db.refresh(monitor)
    assert monitor.early_fired_at is not None
    assert await _events(log, monitor_world.session.id) == []


async def test_two_sessions_changing_in_one_pass_each_get_a_frame(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    first = add_session(db, user, project)
    second = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.COMPLETED)
    arm_run(db, first, run)
    arm_run(db, second, run)
    log = MemorySessionLog()

    await evaluate_monitors(log)

    assert await _events(log, first.id) == ["monitors"]
    assert await _events(log, second.id) == ["monitors"]


# --- delivery wait: a passing study run holds for its verify records ----------


def _delivery_monitor(
    db: Session,
    states: dict[str, str],
    *,
    verdict: str = "pass",
    settled_ago: timedelta = timedelta(minutes=1),
    verify: list[dict[str, str]] | None = None,
    monitor_world: MonitorWorld,
) -> tuple[AgentMonitor, Listing]:
    """An armed monitor on a COMPLETED study run, and a listing showing `states`."""
    run = add_run(
        db,
        project=monitor_world.project,
        study_id=study_for(db, monitor_world.session).id,
        configfile="bundle.yaml",
    )
    add_study_run(
        db,
        monitor_world.session,
        run,
        verdict=verdict,
        verify=verify if verify is not None else [{"stage": "solved", "path": "a.nc"}],
        settled_at=datetime.now(UTC).replace(tzinfo=None) - settled_ago,
    )
    entries = [
        NetworkEntry(
            path=path,
            state=state,
            name=path,
            error="boom" if state == "failed" else None,
            # The real scan stamps a run id on ready entries only.
            run_id=run.id if state == "ready" else None,
            origin="workflow",
        )
        for path, state in states.items()
    ]
    return arm_run(db, monitor_world.session, run), lambda *_: entries


def test_a_passing_study_run_stays_armed_while_a_record_converts(
    db: Session,
    monitor_world: MonitorWorld,
) -> None:
    monitor, listing = _delivery_monitor(
        db, {"a.nc": "converting"}, monitor_world=monitor_world
    )

    evaluate_armed(listing=listing)

    db.refresh(monitor)
    assert monitor.state == MonitorState.ARMED


def test_a_passing_study_run_with_no_listing_entry_stays_armed(
    db: Session,
    monitor_world: MonitorWorld,
) -> None:
    monitor, listing = _delivery_monitor(db, {}, monitor_world=monitor_world)

    evaluate_armed(listing=listing)

    db.refresh(monitor)
    assert monitor.state == MonitorState.ARMED


def test_a_passing_study_run_fires_with_each_state_once_all_are_settled(
    db: Session,
    monitor_world: MonitorWorld,
) -> None:
    monitor, listing = _delivery_monitor(
        db,
        {"a.nc": "ready", "b.nc": "failed"},
        verify=[
            {"stage": "solved", "path": "a.nc"},
            {"stage": "collected", "path": "b.nc"},
        ],
        monitor_world=monitor_world,
    )

    evaluate_armed(listing=listing)

    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED
    assert monitor.outcome["records"] == [
        {"path": "a.nc", "stage": "solved", "state": "ready", "error": None},
        {"path": "b.nc", "stage": "collected", "state": "failed", "error": "boom"},
    ]


def test_a_failed_upload_never_shadows_the_runs_ready_record(
    db: Session,
    monitor_world: MonitorWorld,
) -> None:
    monitor, listing = _delivery_monitor(
        db, {"a.record": "ready"}, monitor_world=monitor_world
    )
    [ready] = listing()
    ready.source_path = "a.nc"
    upload = NetworkEntry(
        path="a.nc", state="failed", name="a", error="boom", origin="upload"
    )

    evaluate_armed(listing=lambda *_: [upload, ready])

    db.refresh(monitor)
    assert monitor.outcome["records"] == [
        {"path": "a.nc", "stage": "solved", "state": "ready", "error": None}
    ]


def test_a_passing_study_run_fires_at_the_wait_cap_with_converting(
    db: Session,
    monitor_world: MonitorWorld,
) -> None:
    monitor, listing = _delivery_monitor(
        db,
        {},
        settled_ago=monitors_module.DELIVERY_WAIT + timedelta(seconds=1),
        monitor_world=monitor_world,
    )

    evaluate_armed(listing=listing)

    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED
    assert monitor.outcome["records"] == [
        {"path": "a.nc", "stage": "solved", "state": "converting", "error": None}
    ]


def _earlier_runs_record(
    db: Session, written: timedelta, monitor_world: MonitorWorld
) -> AgentMonitor:
    """A passing study run whose one verify path holds a ready record of an
    earlier run, the file written `written` relative to the run's start."""
    monitor, _ = _delivery_monitor(
        db,
        {},
        verify=[{"stage": "prepared", "path": "p.nc"}],
        monitor_world=monitor_world,
    )
    run = db.get(Run, monitor.subject_id)
    assert run is not None
    started = datetime.now(UTC) - timedelta(minutes=5)
    run.started_at = started.replace(tzinfo=None)
    db.commit()
    source = put_file(run.project, "p.nc")
    stamp = (started + written).timestamp()
    os.utime(source, (stamp, stamp))
    entry = NetworkEntry(
        path="p.record",
        source_path="p.nc",
        state="ready",
        name="p",
        run_id=uuid.uuid4(),
        origin="workflow",
    )
    evaluate_armed(listing=lambda *_: [entry])
    db.refresh(monitor)
    return monitor


def test_an_earlier_runs_record_of_a_file_the_run_left_alone_counts(
    db: Session,
    monitor_world: MonitorWorld,
) -> None:
    monitor = _earlier_runs_record(
        db, written=timedelta(hours=-1), monitor_world=monitor_world
    )

    assert monitor.state == MonitorState.FIRED
    assert monitor.outcome["records"] == [
        {"path": "p.nc", "stage": "prepared", "state": "ready", "error": None}
    ]


def test_an_earlier_runs_record_of_a_file_the_run_rewrote_still_converts(
    db: Session,
    monitor_world: MonitorWorld,
) -> None:
    monitor = _earlier_runs_record(
        db, written=timedelta(minutes=1), monitor_world=monitor_world
    )

    assert monitor.state == MonitorState.ARMED


def test_many_verify_paths_are_matched_against_many_entries_in_linear_time(
    db: Session,
    monitor_world: MonitorWorld,
) -> None:
    paths = [f"n{i}.nc" for i in range(30_000)]
    monitor, listing = _delivery_monitor(
        db,
        dict.fromkeys(paths, "ready"),
        verify=[{"stage": "solved", "path": path} for path in paths],
        monitor_world=monitor_world,
    )
    entries = listing()

    started = time.perf_counter()
    evaluate_armed(listing=lambda *_: entries)

    assert time.perf_counter() - started < 5

    db.refresh(monitor)
    monitor.state = MonitorState.ARMED
    db.commit()
    with memory_limit(100):
        evaluate_armed(listing=lambda *_: entries)

    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED
    assert [r["path"] for r in monitor.outcome["records"]] == paths
    assert {r["state"] for r in monitor.outcome["records"]} == {"ready"}


def test_a_repeated_verify_path_is_matched_once(
    db: Session,
    monitor_world: MonitorWorld,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monitor, _ = _delivery_monitor(
        db,
        {},
        settled_ago=monitors_module.DELIVERY_WAIT + timedelta(seconds=1),
        verify=[{"stage": "solved", "path": "a.nc"}] * 10_000,
        monitor_world=monitor_world,
    )
    run = db.get(Run, monitor.subject_id)
    assert run is not None
    run.started_at = (datetime.now(UTC) - timedelta(minutes=5)).replace(tzinfo=None)
    db.commit()
    source = put_file(run.project, "a.nc")
    other_run = uuid.uuid4()
    entries = [
        NetworkEntry(
            path=f"r{i}.record",
            source_path="a.nc",
            state="ready",
            name="a",
            run_id=other_run,
            origin="workflow",
        )
        for i in range(10_000)
    ]
    stats = 0
    real_stat = os.stat

    def counting_stat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        nonlocal stats
        if str(path) == str(source.resolve()):
            stats += 1
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", counting_stat)
    resolve_workdir_file(run.project, "a.nc", fetch=False).stat()
    one_lookup, stats = stats, 0

    started = time.perf_counter()
    evaluate_armed(listing=lambda *_: entries)

    assert time.perf_counter() - started < 5
    assert stats == one_lookup > 0
    db.refresh(monitor)
    assert [r["state"] for r in monitor.outcome["records"]] == ["converting"] * 10_000


@pytest.mark.parametrize(
    ("verdict", "verify"),
    [("fail", None), ("pass", [])],
    ids=["another-verdict", "pass-without-verify-networks"],
)
def test_a_study_run_with_no_records_to_wait_for_fires_at_once(
    db: Session,
    verdict: str,
    verify: list[dict[str, str]] | None,
    monitor_world: MonitorWorld,
) -> None:
    monitor, listing = _delivery_monitor(
        db,
        {"a.nc": "converting"},
        verdict=verdict,
        verify=verify,
        monitor_world=monitor_world,
    )

    evaluate_armed(listing=listing)

    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED
    assert "records" not in monitor.outcome


def test_a_pass_rewritten_before_delivery_still_gets_its_records(
    db: Session,
    monitor_world: MonitorWorld,
) -> None:
    from pypsa_app.backend.models import StudyRun

    monitor, converting = _delivery_monitor(
        db, {"a.nc": "converting"}, verdict="infra-error", monitor_world=monitor_world
    )
    evaluate_armed(listing=converting)
    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED
    assert "records" not in monitor.outcome
    # Settlement rewrites the provisional verdict to a pass before delivery.
    row = db.get(StudyRun, monitor.subject_id)
    row.verdict = "pass"
    row.settled_at = datetime.now(UTC).replace(tzinfo=None)
    db.commit()

    wakes = monitors_module.pending_wakes(db, monitor.session_id)
    resume_module._stamp_and_note(db, wakes.settled, wakes.early, uuid.uuid4())
    db.commit()

    entries = converting(db, None)
    for e in entries:
        e.state = "ready"
        e.run_id = monitor.subject_id
    evaluate_armed(listing=lambda *_: entries)
    evaluate_armed(listing=lambda *_: entries)
    db.refresh(monitor)
    assert (monitor.outcome or {}).get("records"), (
        "the pass went out without its verify records and is never re-evaluated: "
        f"state={monitor.state}, outcome={monitor.outcome}, "
        f"watermark={monitor.settled_at}, verdict_at={row.settled_at}"
    )
