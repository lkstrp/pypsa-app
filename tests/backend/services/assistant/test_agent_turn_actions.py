"""`turn_actions`: what a turn's tools do to the session's project, over the turn's
own `Access`. Each action reproduces the result of the back-channel route it was
lifted from, and every write refuses a viewer."""

from __future__ import annotations

import inspect
import uuid
from functools import partial
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend.database import db_now
from pypsa_app.backend.errors import ForbiddenError, NotFoundError, UnprocessableError
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import (
    AgentMonitor,
    AgentSession,
    Job,
    MonitorKind,
    Project,
    ProjectRole,
    Run,
    RunStatus,
    User,
)
from pypsa_app.backend.services.assistant import turn_actions
from tests.support.agent_monitors import add_run, add_session
from tests.support.settings import settings_override
from tests.support.users import add_project, add_user, editor_access

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.access.policy import Access


class _Turn:
    """A session in a project, with an editor's and a viewer's Access to it."""

    def __init__(self, db: Session) -> None:
        self.user: User = add_user(db)
        self.project: Project = add_project(db, self.user)
        self.session: AgentSession = add_session(db, self.user, self.project)
        self.access: Access = editor_access(self.project, self.user)
        self.viewer: Access = editor_access(self.project, self.user, ProjectRole.VIEWER)


async def _passed(
    acts: dict[str, Callable[[], Any]], refusal: type[Exception], word: str = ""
) -> dict[str, Any]:
    """What each act not stopped by `refusal` answered, or a refusal without `word`."""
    passed: dict[str, Any] = {}
    for name, act in acts.items():
        try:
            answer = act()
            passed[name] = await answer if inspect.isawaitable(answer) else answer
        except refusal as e:
            if word not in str(e):
                passed[name] = str(e)
    return passed


@pytest.fixture
def turn(engine_db: Session) -> _Turn:
    return _Turn(engine_db)


@pytest.fixture
def data_dir(tmp_path: Path) -> None:
    settings_override(mode="server", app={"data_dir": str(tmp_path)})


def _monitors(db: Session, turn: _Turn) -> list[AgentMonitor]:
    db.expire_all()
    return list(db.query(AgentMonitor).filter_by(session_id=turn.session.id))


# session_live_run


def test_live_run_is_empty_when_idle(engine_db: Session, turn: _Turn) -> None:
    live = turn_actions.session_live_run(engine_db, turn.session)

    assert live.model_dump() == {
        "run_id": None,
        "status": None,
        "name": None,
        "cancellable": False,
    }


def test_live_run_reports_the_sessions_own_dispatch_as_cancellable(
    engine_db: Session, turn: _Turn
) -> None:
    run = add_run(
        engine_db, project=turn.project, status=RunStatus.RUNNING, configfile="a.yaml"
    )
    run.agent_session_id = turn.session.id
    engine_db.commit()

    live = turn_actions.session_live_run(engine_db, turn.session)

    assert live.run_id == run.id
    assert live.status == "RUNNING"
    assert live.cancellable is True


def test_live_run_reports_a_foreign_run_as_not_cancellable(
    engine_db: Session, turn: _Turn
) -> None:
    run = add_run(engine_db, project=turn.project, status=RunStatus.QUEUED)

    live = turn_actions.session_live_run(engine_db, turn.session)

    assert live.run_id == run.id
    assert live.cancellable is False


# session_run_view


def test_run_view_reads_the_row_and_allows_a_viewer(
    engine_db: Session, turn: _Turn
) -> None:
    run = add_run(
        engine_db,
        project=turn.project,
        status=RunStatus.RUNNING,
        exit_code=None,
        configfile="config/a.yaml",
    )

    view = turn_actions.session_run_view(
        engine_db, turn.viewer, turn.session, run.id, log_lines=0
    )

    assert view.run_id == run.id
    assert view.status == "RUNNING"
    assert view.configfile == "config/a.yaml"
    assert view.cancelling is False


def test_run_view_of_another_project_is_not_found(
    engine_db: Session, turn: _Turn
) -> None:
    other = add_project(engine_db, turn.user, name="other")
    run = add_run(engine_db, project=other)

    with pytest.raises(NotFoundError):
        turn_actions.session_run_view(
            engine_db, turn.access, turn.session, run.id, log_lines=0
        )
    with pytest.raises(NotFoundError):
        turn_actions.session_run_view(
            engine_db, turn.access, turn.session, uuid.uuid4(), log_lines=0
        )


# cancel_session_run_action


def _own_run(db: Session, turn: _Turn, status: RunStatus = RunStatus.QUEUED) -> Run:
    run = add_run(db, project=turn.project, status=status, exit_code=None)
    run.agent_session_id = turn.session.id
    db.commit()
    return run


async def test_cancel_settles_an_unheld_run_and_leaves_the_stop_to_the_job(
    engine_db: Session, turn: _Turn
) -> None:
    run = _own_run(engine_db, turn)

    result = await turn_actions.cancel_session_run_action(
        engine_db, turn.access, turn.session, run.id
    )

    assert (result.cancelled, result.cancelling) == (True, False)
    assert result.status == RunStatus.CANCELLED
    assert queue.open_job(engine_db, "stop", run.id) is not None


async def test_cancel_only_flags_a_run_a_worker_holds(
    engine_db: Session, turn: _Turn
) -> None:
    run = _own_run(engine_db, turn, RunStatus.RUNNING)
    job = queue.enqueue(
        engine_db, "run", run.id, group_key=f"project:{turn.project.id}"
    )
    engine_db.commit()
    engine_db.query(Job).filter_by(id=job.id).update(
        {"claimed_by": uuid.uuid4(), "lease_until": db_now(queue.LEASE["run"])}
    )
    engine_db.commit()

    result = await turn_actions.cancel_session_run_action(
        engine_db, turn.access, turn.session, run.id
    )

    assert (result.cancelled, result.cancelling) == (True, True)
    assert result.status == RunStatus.RUNNING


async def test_cancel_of_a_settled_run_reports_not_cancelled(
    engine_db: Session, turn: _Turn
) -> None:
    run = _own_run(engine_db, turn, RunStatus.COMPLETED)

    result = await turn_actions.cancel_session_run_action(
        engine_db, turn.access, turn.session, run.id
    )

    assert (result.cancelled, result.cancelling) == (False, False)


async def test_cancel_refuses_a_run_the_session_did_not_dispatch(
    engine_db: Session, turn: _Turn
) -> None:
    run = add_run(engine_db, project=turn.project, status=RunStatus.RUNNING)

    with pytest.raises(ForbiddenError):
        await turn_actions.cancel_session_run_action(
            engine_db, turn.access, turn.session, run.id
        )


async def test_a_viewer_starts_stops_and_watches_nothing(
    engine_db: Session, turn: _Turn
) -> None:
    run = _own_run(engine_db, turn)
    viewer = (engine_db, turn.viewer, turn.session)
    acts: dict[str, Callable[[], Any]] = {
        "cancel": lambda: turn_actions.cancel_session_run_action(*viewer, run.id),
        "arm": lambda: turn_actions.arm_session_monitor(
            *viewer, subject_id=run.id, timeout=None
        ),
        "start": lambda: turn_actions.start_session_run(
            *viewer,
            configfile="a.yaml",
            targets=None,
            snakemake_args=None,
            backend=None,
        ),
        "submit": lambda: turn_actions.submit_session_bundle(
            *viewer, backend=None, require_review=False
        ),
    }

    assert await _passed(acts, ForbiddenError) == {}

    assert _monitors(engine_db, turn) == []
    assert engine_db.get(Run, run.id).status == RunStatus.QUEUED


# arm_session_monitor


def test_arm_monitor_watches_a_project_run(engine_db: Session, turn: _Turn) -> None:
    run = add_run(engine_db, project=turn.project, status=RunStatus.RUNNING)

    response = turn_actions.arm_session_monitor(
        engine_db, turn.access, turn.session, subject_id=run.id, timeout=None
    )

    assert response.kind == "run"
    assert response.subject_id == run.id
    assert response.state == "armed"
    assert response.run_status == "RUNNING"
    (monitor,) = _monitors(engine_db, turn)
    assert monitor.deadline is None


def test_arm_monitor_with_the_projects_id_is_a_404(
    engine_db: Session, turn: _Turn
) -> None:
    with pytest.raises(NotFoundError):
        turn_actions.arm_session_monitor(
            engine_db,
            turn.access,
            turn.session,
            subject_id=turn.project.id,
            timeout=60,
        )

    assert _monitors(engine_db, turn) == []


def test_arm_monitor_honours_a_timeout(engine_db: Session, turn: _Turn) -> None:
    run = add_run(engine_db, project=turn.project, status=RunStatus.RUNNING)

    turn_actions.arm_session_monitor(
        engine_db, turn.access, turn.session, subject_id=run.id, timeout=60
    )

    (monitor,) = _monitors(engine_db, turn)
    assert monitor.deadline is not None
    assert (monitor.deadline - monitor.created_at).total_seconds() == pytest.approx(
        60, abs=5
    )


# start_session_run


async def test_start_run_dispatches_in_the_project_and_arms_its_monitor(
    engine_db: Session, turn: _Turn, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = uuid.uuid4()
    targets: list[Any] = []

    def fake_resolve(db, *, access, backend_name):
        targets.append((access.user, access.project, backend_name))
        return "backend-row", "workflow-url"

    captured: list[Any] = []

    async def dispatch(db, *, access, backend, params):
        captured.append((access, backend, params))
        return SimpleNamespace(id=run_id, status=RunStatus.QUEUED)

    monkeypatch.setattr(turn_actions, "resolve_run_target", fake_resolve)
    monkeypatch.setattr(turn_actions, "dispatch_run", dispatch)

    response = await turn_actions.start_session_run(
        engine_db,
        turn.access,
        turn.session,
        configfile="config/a.yaml",
        targets=["results/n.nc"],
        snakemake_args=["--cores", "4"],
        backend="zecm",
    )

    assert targets == [(turn.user, turn.project, "zecm")]
    ((access, backend, run_params),) = captured
    assert (access, backend) == (turn.access, "backend-row")
    assert run_params.workflow == "workflow-url"
    assert run_params.configfile == "config/a.yaml"
    assert run_params.snakemake_args == ["--cores", "4", "--", "results/n.nc"]
    assert run_params.agent_session_id == turn.session.id
    (monitor,) = _monitors(engine_db, turn)
    assert (response.run_id, response.status, response.name) == (
        run_id,
        RunStatus.QUEUED,
        "config/a.yaml",
    )
    assert response.monitor_id == monitor.id
    assert (monitor.kind, monitor.subject_id) == (MonitorKind.RUN, run_id)


async def test_start_run_without_targets_or_args_passes_none(
    engine_db: Session, turn: _Turn, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: list[Any] = []

    async def dispatch(db, *, access, backend, params):
        captured.append(params)
        return SimpleNamespace(id=uuid.uuid4(), status=RunStatus.QUEUED)

    monkeypatch.setattr(turn_actions, "resolve_run_target", lambda *a, **k: ("b", "w"))
    monkeypatch.setattr(turn_actions, "dispatch_run", dispatch)

    await turn_actions.start_session_run(
        engine_db,
        turn.access,
        turn.session,
        configfile="a.yaml",
        targets=None,
        snakemake_args=None,
        backend=None,
    )

    assert captured[0].snakemake_args is None


# argument limits


async def test_an_argument_out_of_range_is_refused(
    engine_db: Session, turn: _Turn, data_dir: None
) -> None:
    editor = (engine_db, turn.access, turn.session)

    def arm(timeout: int) -> Any:
        return turn_actions.arm_session_monitor(
            *editor, subject_id=uuid.uuid4(), timeout=timeout
        )

    def start(configfile: str) -> Any:
        return turn_actions.start_session_run(
            *editor,
            configfile=configfile,
            targets=None,
            snakemake_args=None,
            backend=None,
        )

    for word, act, values in (
        ("timeout", arm, (0, 7201)),
        ("configfile", start, ("", "x" * 513)),
    ):
        acts = {f"{word} {value!r:.9}": partial(act, value) for value in values}
        assert await _passed(acts, UnprocessableError, word) == {}

    assert _monitors(engine_db, turn) == []
