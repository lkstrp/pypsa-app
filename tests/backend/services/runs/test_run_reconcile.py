"""The stuck-run sweep: queue age against unserved jobs rows, max duration.

Runs over ``engine_db`` so both databases are exercised. The tick that calls the sweep
is covered by ``test_tick.py``, and the lifespan wiring tests at the end share this
file's helpers.
"""

from __future__ import annotations

import logging
import uuid
from datetime import timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.orm import Session

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend import boot
from pypsa_app.backend import cache as cache_module
from pypsa_app.backend.database import db_now, new_session
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.main import create_app
from pypsa_app.backend.models import (
    ComputeBackendRow,
    Instance,
    Job,
    Run,
    RunStatus,
    utcnow,
)
from pypsa_app.backend.services.runs import reconcile
from pypsa_app.backend.services.runs.backend_sync import LOCAL_BACKEND_NAME
from pypsa_app.backend.services.runs.exec_host import ExecHostMismatchError
from pypsa_app.backend.services.runs.status import REASON_NO_WORKER, REASON_TIMED_OUT
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend
from tests.support.jobs import assert_one_archive_log
from tests.support.settings import settings_override
from tests.support.statements import database_clock_ahead
from tests.support.users import add_project, add_user
from tests.support.worker import IdleWorker

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from sqlalchemy.orm import ORMExecuteState


@pytest.fixture
def _caps(db_engine: object) -> None:
    # The caps are server-only, the lifespan tests below build their own settings.
    settings_override(mode="server", runs={"max_queue_age": 60, "max_duration": 60})


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    return {"mode": "server"}


@pytest.fixture
def before_settle() -> Iterator[Callable[[uuid.UUID, Callable[[], None]], None]]:
    """Register a hook that fires once, just before the first UPDATE of a run."""
    pending: dict[uuid.UUID, Callable[[], None]] = {}

    def _intercept(state: ORMExecuteState) -> None:
        if not state.is_update:
            return
        params = state.statement.compile().params.values()
        for run_id in [i for i in pending if i in params]:
            pending.pop(run_id)()

    event.listen(Session, "do_orm_execute", _intercept)
    yield pending.__setitem__
    event.remove(Session, "do_orm_execute", _intercept)
    assert not pending, "the sweep never wrote the hooked run"


def _run(
    db: Session,
    *,
    status: RunStatus,
    created_age: int = 0,
    started_age: int | None = None,
    claimed: bool = False,
    lapsed: bool = False,
    job: bool = True,
) -> uuid.UUID:
    project = add_project(db, add_user(db))
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="pypsa-eur",
        status=status,
    )
    db.add(run)
    db.flush()
    run.created_at = db_now(-timedelta(seconds=created_age))
    if started_age is not None:
        run.started_at = db_now(-timedelta(seconds=started_age))
    if job:
        row = queue.enqueue(db, "run", run.id, group_key=None)
        if claimed:
            row.claimed_by = uuid.uuid4()
            row.lease_until = db_now(timedelta(seconds=-60 if lapsed else 60))
    db.commit()
    return run.id


def _worker(db: Session, *, kinds: str = ",run,") -> None:
    db.add(
        Instance(
            id=uuid.uuid4(),
            started_at=db_now(),
            heartbeat_at=db_now(),
            hostname="h",
            pid=1,
            kinds=kinds,
        )
    )
    db.commit()


def _failed(db: Session) -> set[uuid.UUID]:
    """The ids of the runs settled FAILED."""
    db.expire_all()
    return set(db.scalars(select(Run.id).where(Run.status == RunStatus.FAILED)))


def _stop_groups(db: Session) -> list[str | None]:
    """The group key of every open `stop` job."""
    return sorted(
        db.scalars(
            select(Job.group_key).where(Job.kind == "stop", Job.done_at.is_(None))
        )
    )


def _status(db: Session, run_id: uuid.UUID) -> RunStatus:
    db.expire_all()
    return db.get(Run, run_id).status


@pytest.mark.usefixtures("_caps")
async def test_run_ages_are_measured_on_the_app_clock(engine_db: Session) -> None:
    queued = _run(engine_db, status=RunStatus.QUEUED)
    running = _run(engine_db, status=RunStatus.RUNNING)
    engine_db.get(Run, queued).created_at = utcnow()
    engine_db.get(Run, running).started_at = utcnow()
    engine_db.commit()

    with database_clock_ahead(timedelta(hours=1)):
        assert await reconcile.sweep_stuck_runs() == 0


# --- queue age ---------------------------------------------------------------


@pytest.mark.usefixtures("_caps")
async def test_the_queue_age_sweep_settles_only_orphaned_aged_runs(
    engine_db: Session,
) -> None:
    names: dict[uuid.UUID, str] = {}

    def queued(name: str, **run_args: object) -> None:
        run_args = {"created_age": 3600, **run_args}
        names[_run(engine_db, status=RunStatus.QUEUED, **run_args)] = name

    def failed() -> set[str]:
        return {names[run_id] for run_id in _failed(engine_db)}

    queued("within the cap", created_age=1)
    queued("claimed", claimed=True)
    queued("no open job", job=False)
    queued("lapsed", claimed=True, lapsed=True)
    assert await reconcile.sweep_stuck_runs() == 1
    assert failed() == {"lapsed"}

    _worker(engine_db, kinds=",task,")
    queued("beside a tasks-only worker")
    assert await reconcile.sweep_stuck_runs() == 1
    assert failed() == {"lapsed", "beside a tasks-only worker"}

    _worker(engine_db)
    queued("unclaimed beside a run worker")
    queued("claimed beside a run worker", claimed=True)
    queued("lapsed beside a run worker", claimed=True, lapsed=True)
    assert await reconcile.sweep_stuck_runs() == 0
    assert failed() == {"lapsed", "beside a tasks-only worker"}


@pytest.mark.usefixtures("_caps")
async def test_a_launch_that_started_the_run_beats_the_queue_age_write(
    engine_db: Session,
    before_settle: Callable[[uuid.UUID, Callable[[], None]], None],
) -> None:
    run_id = _run(engine_db, status=RunStatus.QUEUED, created_age=3600)

    def _start() -> None:
        with new_session() as other:
            other.get(Run, run_id).status = RunStatus.RUNNING
            other.commit()

    before_settle(run_id, _start)

    assert await reconcile.sweep_stuck_runs() == 0
    engine_db.expire_all()
    row = engine_db.get(Run, run_id)
    assert (row.status, row.status_reason) == (RunStatus.RUNNING, None)


# --- max duration ------------------------------------------------------------


@pytest.mark.usefixtures("_caps")
async def test_a_running_run_past_the_cap_fails_and_its_job_is_stopped(
    engine_db: Session,
) -> None:
    run_id = _run(engine_db, status=RunStatus.RUNNING, started_age=3600, claimed=True)
    _worker(engine_db)

    assert await reconcile.sweep_stuck_runs() == 1

    assert _failed(engine_db) == {run_id}
    assert _stop_groups(engine_db) == [f"run:{run_id}"]
    engine_db.expire_all()
    row = engine_db.get(Run, run_id)
    assert (row.status, row.status_reason) == (RunStatus.FAILED, REASON_TIMED_OUT)
    assert_one_archive_log(run_id)


@pytest.mark.usefixtures("_caps")
async def test_a_running_run_within_the_cap_or_without_started_at_is_left_alone(
    engine_db: Session,
) -> None:
    young = _run(engine_db, status=RunStatus.RUNNING, started_age=1)
    unstarted = _run(engine_db, status=RunStatus.RUNNING, created_age=3600)

    assert await reconcile.sweep_stuck_runs() == 0
    assert _status(engine_db, young) == RunStatus.RUNNING
    assert _status(engine_db, unstarted) == RunStatus.RUNNING


@pytest.mark.usefixtures("_caps")
async def test_a_run_deleted_mid_sweep_is_skipped_and_the_others_still_settle(
    engine_db: Session,
    before_settle: Callable[[uuid.UUID, Callable[[], None]], None],
) -> None:
    doomed = _run(engine_db, status=RunStatus.RUNNING, started_age=3600)
    survivor = _run(engine_db, status=RunStatus.RUNNING, started_age=3600)

    def _delete() -> None:
        with new_session() as other:
            other.delete(other.get(Run, doomed))
            other.commit()

    before_settle(doomed, _delete)

    assert await reconcile.sweep_stuck_runs() == 1

    assert _failed(engine_db) == {survivor}
    assert _stop_groups(engine_db) == [f"run:{survivor}"]
    engine_db.expire_all()
    row = engine_db.get(Run, survivor)
    assert (row.status, row.status_reason) == (RunStatus.FAILED, REASON_TIMED_OUT)
    assert engine_db.get(Run, doomed) is None


@pytest.mark.usefixtures("_caps")
async def test_one_sweep_settles_aged_queued_and_over_long_running_runs_together(
    engine_db: Session,
) -> None:
    queued = [_run(engine_db, status=RunStatus.QUEUED, created_age=3600) for _ in "ab"]
    running = [
        _run(engine_db, status=RunStatus.RUNNING, started_age=3600) for _ in "ab"
    ]

    assert await reconcile.sweep_stuck_runs() == 4

    assert _failed(engine_db) == {*queued, *running}
    assert _stop_groups(engine_db) == sorted(f"run:{i}" for i in running)
    engine_db.expire_all()
    for run_id, reason in [(i, REASON_NO_WORKER) for i in queued] + [
        (i, REASON_TIMED_OUT) for i in running
    ]:
        row = engine_db.get(Run, run_id)
        assert (row.status, row.status_reason) == (RunStatus.FAILED, reason)

    assert await reconcile.sweep_stuck_runs() == 0


# --- lifespan wiring ---------------------------------------------------------


def _active_backend_names() -> set[str]:
    with new_session() as db:
        return set(
            db.scalars(
                select(ComputeBackendRow.name).where(ComputeBackendRow.is_active)
            )
        )


def test_lifespan_server_boot_with_a_backends_file_syncs_the_slurm_ssh_backend(
    engine_db: Session,
    monkeypatch: pytest.MonkeyPatch,
    fake_session_store,
    tmp_path: Path,
) -> None:
    """The boot syncs the file's backend and the exec runtime's own `local` row."""
    monkeypatch.setattr(boot, "check_server_infrastructure", lambda _settings: None)
    backends_path = tmp_path / "backends.yaml"
    backends_path.write_text(
        "backends:\n"
        "  - name: cluster\n"
        "    type: slurm-ssh\n"
        "    host: cluster.invalid\n"
        "    user: runner\n"
        "    key_path: /keys/id_ed25519\n"
        "    known_hosts: /keys/known_hosts\n"
        "    remote_root: /scratch/pypsa-app\n"
    )
    settings_override(
        infra={"redis_url": "redis://:pw@localhost:6379/0", "ratelimit_enabled": False},
        runs={
            "exec_runtime": "unsafe-process",
            "backends_file": str(backends_path),
        },
    )
    cache_module.service.install(SimpleNamespace(ping=lambda: True))
    install_fake_backend(FakeComputeBackend())

    app = create_app(
        worker_factory=IdleWorker, serve_file_host=False, require_local_token=False
    )
    with TestClient(app):
        assert _active_backend_names() == {"cluster", LOCAL_BACKEND_NAME}

    with new_session() as db:
        rows = db.scalars(select(ComputeBackendRow)).all()
        assert {row.name: (row.type, row.is_active) for row in rows} == {
            "cluster": ("slurm-ssh", True),
            LOCAL_BACKEND_NAME: ("local", True),
        }


def test_lifespan_server_boot_with_no_backends_file_deactivates_stale_rows(
    engine_db: Session,
    monkeypatch: pytest.MonkeyPatch,
    fake_session_store,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """No backends file on disk still calls `sync_backends(db, [])`, so the rows
    of an earlier boot's file and exec runtime deactivate instead of lingering."""
    monkeypatch.setattr(boot, "check_server_infrastructure", lambda _settings: None)
    settings_override(
        infra={"redis_url": "redis://:pw@localhost:6379/0", "ratelimit_enabled": False}
    )
    assert settings_module.settings.runs_enabled is False
    with new_session() as db:
        db.add(ComputeBackendRow(name="stale", type="slurm-ssh"))
        db.add(ComputeBackendRow(name=LOCAL_BACKEND_NAME, type="local"))
        db.commit()
    cache_module.service.install(SimpleNamespace(ping=lambda: True))

    app = create_app(
        worker_factory=IdleWorker, serve_file_host=False, require_local_token=False
    )
    with caplog.at_level(logging.INFO, logger=boot.__name__), TestClient(app):
        assert _active_backend_names() == set()
    assert "No compute backends configured" in caplog.text

    with new_session() as db:
        rows = db.scalars(select(ComputeBackendRow)).all()
        assert {row.name: row.is_active for row in rows} == {
            "stale": False,
            LOCAL_BACKEND_NAME: False,
        }


def test_lifespan_server_boot_with_local_off_fails_a_queued_local_run(
    engine_db: Session,
    monkeypatch: pytest.MonkeyPatch,
    fake_session_store,
    tmp_path: Path,
) -> None:
    """PYPSA_APP_RUNS_LOCAL_ENABLED=false retires the sentinel and fails a run
    still queued on it, naming the setting, while boot completes."""
    monkeypatch.setattr(boot, "check_server_infrastructure", lambda _settings: None)
    backends_path = tmp_path / "backends.yaml"
    backends_path.write_text(
        "backends:\n  - {name: cluster, type: slurm-ssh, host: cluster.invalid}\n"
    )
    settings_override(
        infra={"redis_url": "redis://:pw@localhost:6379/0", "ratelimit_enabled": False},
        runs={
            "exec_runtime": "unsafe-process",
            "local_enabled": False,
            "backends_file": str(backends_path),
        },
    )
    cache_module.service.install(SimpleNamespace(ping=lambda: True))
    run_id = _run(engine_db, status=RunStatus.QUEUED)
    local = ComputeBackendRow(name=LOCAL_BACKEND_NAME, type="local")
    engine_db.add(local)
    engine_db.flush()
    engine_db.get(Run, run_id).backend_id = local.id
    engine_db.commit()

    with TestClient(
        create_app(
            worker_factory=IdleWorker, serve_file_host=False, require_local_token=False
        )
    ):
        assert _active_backend_names() == {"cluster"}

    engine_db.expire_all()
    run = engine_db.get(Run, run_id)
    assert run.status is RunStatus.FAILED
    assert "PYPSA_APP_RUNS_LOCAL_ENABLED" in run.status_reason
    assert engine_db.get(ComputeBackendRow, local.id).is_active is False
    assert _failed(engine_db) == {run_id}


def test_lifespan_server_boot_with_an_explicit_missing_backends_file_refuses_to_boot(
    engine_db: Session,
    monkeypatch: pytest.MonkeyPatch,
    fake_session_store,
    tmp_path: Path,
) -> None:
    """An explicitly configured backends file that does not exist on disk
    must fail boot rather than silently run with no backends. Unlike the
    default path (unset setting), a caller who names a path this way
    almost certainly typoed it or forgot to mount it."""
    monkeypatch.setattr(boot, "check_server_infrastructure", lambda _settings: None)
    missing_path = tmp_path / "does-not-exist.yaml"
    settings_override(
        infra={"redis_url": "redis://:pw@localhost:6379/0", "ratelimit_enabled": False},
        runs={"backends_file": str(missing_path)},
    )
    cache_module.service.install(SimpleNamespace(ping=lambda: True))

    app = create_app(
        worker_factory=IdleWorker, serve_file_host=False, require_local_token=False
    )
    with pytest.raises(UnavailableError, match=str(missing_path)), TestClient(app):
        pass


class TestLocalBoot:
    """Local mode, which has no postgres leg."""

    @pytest.fixture
    def settings_overrides(self) -> dict[str, object]:
        return {"mode": "local"}

    def test_lifespan_refuses_to_boot_on_an_exec_host_mismatch(
        self, engine_db: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """`verify_exec_host_runtime` raising in the lifespan stops the app serving."""

        async def _raise(_settings: object) -> None:
            msg = "PYPSA_APP_RUNS_EXEC_RUNTIME=microvm but the exec host runs disabled"
            raise ExecHostMismatchError(msg)

        monkeypatch.setattr(boot, "verify_exec_host_runtime", _raise)

        app = create_app(
            worker_factory=IdleWorker, serve_file_host=False, require_local_token=False
        )
        with (
            pytest.raises(RuntimeError, match="PYPSA_APP_RUNS_EXEC_RUNTIME"),
            TestClient(app),
        ):
            pass


def test_lifespan_server_boot_with_local_off_stops_a_running_local_run(
    engine_db: Session,
    monkeypatch: pytest.MonkeyPatch,
    fake_session_store,
    tmp_path: Path,
) -> None:
    """A RUNNING run failed on the retired sentinel gets a cancel sent to its job."""
    monkeypatch.setattr(boot, "check_server_infrastructure", lambda _settings: None)
    backends_path = tmp_path / "backends.yaml"
    backends_path.write_text(
        "backends:\n  - {name: cluster, type: slurm-ssh, host: cluster.invalid}\n"
    )
    settings_override(
        infra={"redis_url": "redis://:pw@localhost:6379/0", "ratelimit_enabled": False},
        runs={
            "exec_runtime": "unsafe-process",
            "local_enabled": False,
            "backends_file": str(backends_path),
        },
    )
    cache_module.service.install(SimpleNamespace(ping=lambda: True))
    # The fake even bypasses the inactive-row refusal, so any stop attempt lands.
    fake = install_fake_backend(FakeComputeBackend())
    run_id = _run(engine_db, status=RunStatus.RUNNING)
    local = ComputeBackendRow(name=LOCAL_BACKEND_NAME, type="local")
    engine_db.add(local)
    engine_db.flush()
    engine_db.get(Run, run_id).backend_id = local.id
    engine_db.commit()

    with TestClient(
        create_app(
            worker_factory=IdleWorker, serve_file_host=False, require_local_token=False
        )
    ):
        pass

    engine_db.expire_all()
    assert engine_db.get(Run, run_id).status is RunStatus.FAILED
    assert fake.cancelled == [str(run_id)]
