"""Arming, evaluating and clearing monitors: the run and clone kinds, the pending
set, `_ref_part` and the frames evaluation publishes."""

from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from tests.backend.services.assistant.monitors.helpers import _monitor

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.assistant.monitors import Listing
    from tests.backend.services.assistant.monitors.helpers import MonitorWorld


from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import (
    AgentMonitor,
    MonitorKind,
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
from tests.support.study import study_for
from tests.support.users import add_project, add_user, editor_access
from tests.support.workdir import put_file

# --- arm_monitor -------------------------------------------------------------


def test_arm_monitor_is_idempotent_per_session_and_subject(
    db: Session, monitor_world: MonitorWorld
) -> None:
    subject_id = uuid.uuid4()

    first = monitors_module.arm_monitor(
        db,
        session=monitor_world.session,
        kind=MonitorKind.RUN,
        subject_id=subject_id,
        name="baseline",
        message="watching the run",
    )
    second = monitors_module.arm_monitor(
        db,
        session=monitor_world.session,
        kind=MonitorKind.RUN,
        subject_id=subject_id,
        name="baseline",
        message="watching the run again",
    )

    assert first.id == second.id
    with monitors_module.new_session() as fresh:
        assert fresh.query(AgentMonitor).count() == 1


@pytest.mark.parametrize(
    ("kind", "timeout", "ceiling"),
    [
        (MonitorKind.RUN, timedelta(hours=5), monitors_module.MONITOR_MAX_TIMEOUT),
        (MonitorKind.CLONE, None, monitors_module.CLONE_DEFAULT_TIMEOUT),
    ],
    ids=["capped", "clone-default"],
)
def test_arm_monitor_deadline_lands_on_the_ceiling_for_its_timeout(
    db: Session,
    kind: MonitorKind,
    timeout: timedelta | None,
    ceiling: timedelta,
    monitor_world: MonitorWorld,
) -> None:
    monitor = monitors_module.arm_monitor(
        db,
        session=monitor_world.session,
        kind=kind,
        subject_id=uuid.uuid4(),
        name="baseline",
        message="watching",
        timeout=timeout,
    )

    assert monitor.deadline is not None
    delta = monitor.deadline - monitors_module.utcnow()
    assert delta <= ceiling
    assert delta > ceiling - timedelta(minutes=1)


def test_arm_monitor_run_without_timeout_has_no_deadline(
    db: Session, monitor_world: MonitorWorld
) -> None:
    monitor = monitors_module.arm_monitor(
        db,
        session=monitor_world.session,
        kind=MonitorKind.RUN,
        subject_id=uuid.uuid4(),
        name="baseline",
        message="watching",
    )

    assert monitor.deadline is None


# --- evaluate_monitors: run kind ---------------------------------------------


@pytest.mark.parametrize(
    "status", [RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CRASHED]
)
async def test_evaluate_monitors_run_fires_on_terminal_status(
    db: Session, status: RunStatus, monitor_world: MonitorWorld
) -> None:
    run = add_run(db, project=monitor_world.project, status=status, exit_code=3)
    monitor = monitors_module.arm_monitor(
        db,
        session=monitor_world.session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name=run.workflow,
        message="watching",
    )

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED
    assert monitor.outcome["status"] == status.value
    assert monitor.outcome["exit_code"] == 3
    assert monitor.settled_at is not None


async def test_evaluate_monitors_run_clears_on_cancelled(
    db: Session, monitor_world: MonitorWorld
) -> None:
    run = add_run(db, project=monitor_world.project, status=RunStatus.CANCELLED)
    monitor = monitors_module.arm_monitor(
        db,
        session=monitor_world.session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name=run.workflow,
        message="watching",
    )

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.CLEARED
    assert monitor.outcome == {"status": "CANCELLED"}


async def test_evaluate_monitors_run_clears_on_deleted_run(
    db: Session, monitor_world: MonitorWorld
) -> None:
    monitor = monitors_module.arm_monitor(
        db,
        session=monitor_world.session,
        kind=MonitorKind.RUN,
        subject_id=uuid.uuid4(),
        name="gone",
        message="watching",
    )

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.CLEARED
    assert monitor.outcome == {"status": "deleted"}


async def test_evaluate_monitors_run_without_deadline_never_expires(
    db: Session,
    monitor_world: MonitorWorld,
) -> None:
    run = add_run(db, project=monitor_world.project, status=RunStatus.RUNNING)
    monitor = monitors_module.arm_monitor(
        db,
        session=monitor_world.session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name=run.workflow,
        message="watching",
    )

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.ARMED


# --- evaluate_monitors: clone kind --------------------------------------------


def _clone_monitor(
    db: Session,
    *,
    state: str | None,
    error: str | None = None,
    sha: str | None = None,
    monkeypatch: pytest.MonkeyPatch,
    monitor_world: MonitorWorld,
) -> AgentMonitor:
    """A clone monitor armed on a project whose ``clone_state`` is patched to ``state``.

    A ``None`` state arms on an id that is no project row.
    """
    if sha is not None:
        monitor_world.project.workflow_sha = sha
        db.commit()
    monkeypatch.setattr(monitors_module, "clone_state", lambda _db, _p: (state, error))
    return monitors_module.arm_monitor(
        db,
        session=monitor_world.session,
        kind=MonitorKind.CLONE,
        subject_id=uuid.uuid4() if state is None else monitor_world.project.id,
        name="workflow clone",
        message="watching",
    )


@pytest.mark.parametrize(
    ("state", "error", "sha", "settled", "outcome"),
    [
        (
            "ready",
            None,
            "abc1234",
            MonitorState.FIRED,
            {"state": "ready", "sha": "abc1234"},
        ),
        (
            "failed",
            "clone blew up",
            None,
            MonitorState.FIRED,
            {"state": "failed", "error": "clone blew up"},
        ),
        (None, None, None, MonitorState.CLEARED, {"state": "missing"}),
        ("absent", None, None, MonitorState.CLEARED, {"state": "absent"}),
    ],
    ids=["ready", "failed", "missing-project", "absent"],
)
async def test_evaluate_monitors_clone_settles_on_its_clone_state(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    state: str | None,
    error: str | None,
    sha: str | None,
    settled: MonitorState,
    outcome: dict[str, str],
    monitor_world: MonitorWorld,
) -> None:
    monitor = _clone_monitor(
        db,
        state=state,
        error=error,
        sha=sha,
        monkeypatch=monkeypatch,
        monitor_world=monitor_world,
    )

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == settled
    assert monitor.outcome == outcome


async def test_evaluate_monitors_clone_stays_armed_while_cloning(
    db: Session, monkeypatch: pytest.MonkeyPatch, monitor_world: MonitorWorld
) -> None:
    monitor = _clone_monitor(
        db, state="cloning", monkeypatch=monkeypatch, monitor_world=monitor_world
    )

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.ARMED


async def test_evaluate_monitors_clone_past_deadline_expires(
    db: Session, monkeypatch: pytest.MonkeyPatch, monitor_world: MonitorWorld
) -> None:
    monitor = _clone_monitor(
        db, state="cloning", monkeypatch=monkeypatch, monitor_world=monitor_world
    )
    monitor.deadline = monitors_module.utcnow() - timedelta(seconds=1)
    db.commit()

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.EXPIRED
    assert monitor.outcome == {"expired": True, "state": "cloning"}
    assert monitor.settled_at is not None


def test_arm_by_subject_arms_the_projects_own_clone_only(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    other = add_project(db, user)
    session = add_session(db, user, project)

    monitor = monitors_module.arm_by_subject(
        db,
        access=editor_access(project, user),
        session=session,
        subject_id=project.id,
        timeout=None,
    )

    assert monitor.kind == MonitorKind.CLONE
    assert monitor.name == monitors_module.WORKFLOW_CLONE_NAME
    assert monitor.message == f"Watching the workflow clone of project {project.id}."
    with pytest.raises(NotFoundError):
        monitors_module.arm_by_subject(
            db,
            access=editor_access(project, user),
            session=session,
            subject_id=other.id,
            timeout=None,
        )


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
        kind=MonitorKind.RUN,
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


@pytest.mark.parametrize("state", [MonitorState.FIRED, MonitorState.EXPIRED])
def test_active_monitors_includes_a_settled_undelivered_monitor_as_pending(
    db: Session, state: MonitorState, monitor_world: MonitorWorld
) -> None:
    monitor = _settled_monitor(db, monitor_world, state)

    by_session = monitors_module.active_monitors(db, [monitor_world.session.id])

    assert len(by_session[monitor_world.session.id]) == 1
    response = by_session[monitor_world.session.id][0]
    assert response.id == monitor.id
    assert response.state == state.value
    assert response.settled_at == monitor.settled_at


@pytest.mark.parametrize(
    ("state", "delivered"),
    [(MonitorState.FIRED, True), (MonitorState.CLEARED, False)],
    ids=["delivered-fired", "cleared"],
)
def test_active_monitors_excludes_a_delivered_or_cleared_monitor(
    db: Session, state: MonitorState, monitor_world: MonitorWorld, *, delivered: bool
) -> None:
    _settled_monitor(db, monitor_world, state, delivered=delivered)

    assert monitors_module.active_monitors(db, [monitor_world.session.id]) == {}


# --- _ref_part ---------------------------------------------------------


def test_ref_part_fired_clone_success_yields_finished_status() -> None:
    created = datetime(2026, 1, 1, tzinfo=UTC)
    settled = datetime(2026, 1, 1, 0, 5, tzinfo=UTC)
    monitor = _monitor(
        kind=MonitorKind.CLONE,
        state=MonitorState.FIRED,
        outcome={"state": "ready", "sha": "abc1234"},
        created_at=created,
        settled_at=settled,
    )

    part = resume_module._ref_part(monitor)

    assert part == {
        "type": "clone-ref",
        "project_id": str(monitor.subject_id),
        "name": "widget",
        "status": "finished",
        "error": None,
        "started_at": created.isoformat(),
        "finished_at": settled.isoformat(),
    }


def test_ref_part_fired_clone_failure_yields_failed_status_and_error() -> None:
    monitor = _monitor(
        kind=MonitorKind.CLONE,
        state=MonitorState.FIRED,
        outcome={"state": "failed", "error": "boom"},
        settled_at=datetime(2026, 1, 1, tzinfo=UTC),
    )

    part = resume_module._ref_part(monitor)

    assert part["status"] == "failed"
    assert part["error"] == "boom"


def test_ref_part_expired_clone_yields_timed_out_status_and_finished_at() -> None:
    settled = datetime(2026, 1, 1, tzinfo=UTC)
    monitor = _monitor(
        kind=MonitorKind.CLONE,
        state=MonitorState.EXPIRED,
        outcome={"expired": True, "state": "cloning"},
        settled_at=settled,
    )

    part = resume_module._ref_part(monitor)

    assert part["status"] == "timed_out"
    assert part["error"] is None
    assert part["finished_at"] == settled.isoformat()


def test_ref_part_run_monitor_yields_unchanged_run_ref_shape_in_every_state() -> None:
    cases = [
        (MonitorState.FIRED, {"status": "COMPLETED", "exit_code": 0}),
        (MonitorState.EXPIRED, {"expired": True, "status": "RUNNING"}),
        (MonitorState.CLEARED, {"status": "CANCELLED"}),
    ]
    for state, outcome in cases:
        monitor = _monitor(
            kind=MonitorKind.RUN, state=state, outcome=outcome, name="a.yaml"
        )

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
    db: Session, monkeypatch: pytest.MonkeyPatch, monitor_world: MonitorWorld
) -> None:
    cleared = monitor_world.session
    run = add_run(db, project=monitor_world.project, status=RunStatus.CANCELLED)
    arm_run(db, cleared, run)
    expired = add_session(db, monitor_world.user, monitor_world.project)
    monitor = _clone_monitor(
        db, state="cloning", monkeypatch=monkeypatch, monitor_world=monitor_world
    )
    monitor.session_id = expired.id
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
