"""The stuck-run sweep: queue age against unserved jobs rows, max duration.

Runs over ``engine_db`` so both databases are exercised. The tick that calls the sweep
is covered by ``test_tick.py``, and the lifespan wiring tests at the end share this
file's helpers.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend import boot
from pypsa_app.backend import cache as cache_module
from pypsa_app.backend.database import db_now, new_session
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.main import create_app
from pypsa_app.backend.models import (
    BackendType,
    ComputeBackendRow,
    Instance,
    Run,
    RunStatus,
)
from pypsa_app.backend.services.runs import callback, reconcile
from pypsa_app.backend.services.runs.backend_sync import LOCAL_BACKEND_NAME
from pypsa_app.backend.services.runs.exec_host import ExecHostMismatchError
from pypsa_app.backend.services.runs.status import REASON_NO_WORKER, REASON_TIMED_OUT
from tests.support.callbacks import RecordingSender, record_callbacks
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend
from tests.support.settings import settings_override
from tests.support.users import add_project, add_user
from tests.support.worker import IdleWorker

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.runs.callback import PendingCallback

_HOOK = "http://listener.invalid/hook"


@pytest.fixture
def _caps(db_engine: object) -> None:
    # The caps are server-only, the lifespan tests below build their own settings.
    settings_override(mode="server", runs={"max_queue_age": 60, "max_duration": 60})


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    return {"mode": "server"}


@pytest.fixture
def stopped(monkeypatch: pytest.MonkeyPatch) -> list[uuid.UUID]:
    """Stand in for ``stop_job``, recording the run ids it was asked to stop."""
    calls: list[uuid.UUID] = []

    async def _stop(run_id: uuid.UUID) -> None:
        calls.append(run_id)

    monkeypatch.setattr(reconcile, "stop_job", _stop)
    return calls


@pytest.fixture
def before_transition(
    monkeypatch: pytest.MonkeyPatch,
) -> list[Callable[[uuid.UUID], None]]:
    """Hooks run with the run id just before the sweep's ``transition`` call."""
    hooks: list[Callable[[uuid.UUID], None]] = []
    real = reconcile.transition

    def _hooked(db: Session, run_id: uuid.UUID, *args, **kwargs):
        for hook in hooks:
            hook(run_id)
        return real(db, run_id, *args, **kwargs)

    monkeypatch.setattr(reconcile, "transition", _hooked)
    return hooks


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
        callback_url=_HOOK,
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


def _status(db: Session, run_id: uuid.UUID) -> RunStatus:
    db.expire_all()
    return db.get(Run, run_id).status


# --- queue age ---------------------------------------------------------------


@pytest.mark.usefixtures("_caps")
async def test_an_unclaimed_queued_run_past_the_cap_fails_without_a_worker(
    engine_db: Session, stopped: list[uuid.UUID]
) -> None:
    run_id = _run(engine_db, status=RunStatus.QUEUED, created_age=3600)

    callbacks = await reconcile.sweep_stuck_runs()

    assert [cb.payload["run_id"] for cb in callbacks] == [str(run_id)]
    assert stopped == []
    engine_db.expire_all()
    row = engine_db.get(Run, run_id)
    assert (row.status, row.status_reason) == (RunStatus.FAILED, REASON_NO_WORKER)


@pytest.mark.usefixtures("_caps")
async def test_a_queued_run_within_the_cap_is_left_alone(engine_db: Session) -> None:
    run_id = _run(engine_db, status=RunStatus.QUEUED, created_age=1)

    assert await reconcile.sweep_stuck_runs() == []
    assert _status(engine_db, run_id) == RunStatus.QUEUED


@pytest.mark.usefixtures("_caps")
async def test_a_live_run_worker_keeps_an_aged_queued_run(engine_db: Session) -> None:
    run_id = _run(engine_db, status=RunStatus.QUEUED, created_age=3600)
    _worker(engine_db)

    assert await reconcile.sweep_stuck_runs() == []
    assert _status(engine_db, run_id) == RunStatus.QUEUED


@pytest.mark.usefixtures("_caps")
async def test_a_worker_serving_only_tasks_does_not_keep_an_aged_run(
    engine_db: Session,
) -> None:
    run_id = _run(engine_db, status=RunStatus.QUEUED, created_age=3600)
    _worker(engine_db, kinds=",task,")

    assert len(await reconcile.sweep_stuck_runs()) == 1
    assert _status(engine_db, run_id) == RunStatus.FAILED


@pytest.mark.parametrize("with_worker", [False, True])
@pytest.mark.usefixtures("_caps")
async def test_a_claimed_queued_run_is_left_alone(
    engine_db: Session, *, with_worker: bool
) -> None:
    run_id = _run(engine_db, status=RunStatus.QUEUED, created_age=3600, claimed=True)
    if with_worker:
        _worker(engine_db)

    assert await reconcile.sweep_stuck_runs() == []
    assert _status(engine_db, run_id) == RunStatus.QUEUED


@pytest.mark.usefixtures("_caps")
async def test_a_lapsed_claimed_queued_run_fails_while_no_run_worker_is_live(
    engine_db: Session,
) -> None:
    run_id = _run(
        engine_db,
        status=RunStatus.QUEUED,
        created_age=3600,
        claimed=True,
        lapsed=True,
    )

    assert len(await reconcile.sweep_stuck_runs()) == 1
    assert _status(engine_db, run_id) == RunStatus.FAILED


@pytest.mark.usefixtures("_caps")
async def test_a_lapsed_claimed_queued_run_is_left_alone_with_a_live_worker(
    engine_db: Session,
) -> None:
    run_id = _run(
        engine_db,
        status=RunStatus.QUEUED,
        created_age=3600,
        claimed=True,
        lapsed=True,
    )
    _worker(engine_db)

    assert await reconcile.sweep_stuck_runs() == []
    assert _status(engine_db, run_id) == RunStatus.QUEUED


@pytest.mark.usefixtures("_caps")
async def test_a_queued_run_without_an_open_job_is_left_alone(
    engine_db: Session,
) -> None:
    run_id = _run(engine_db, status=RunStatus.QUEUED, created_age=3600, job=False)

    assert await reconcile.sweep_stuck_runs() == []
    assert _status(engine_db, run_id) == RunStatus.QUEUED


@pytest.mark.usefixtures("_caps")
async def test_a_launch_that_started_the_run_beats_the_queue_age_write(
    engine_db: Session, before_transition: list[Callable[[uuid.UUID], None]]
) -> None:
    run_id = _run(engine_db, status=RunStatus.QUEUED, created_age=3600)

    def _start(_run_id: uuid.UUID) -> None:
        with new_session() as other:
            other.get(Run, run_id).status = RunStatus.RUNNING
            other.commit()

    before_transition.append(_start)

    assert await reconcile.sweep_stuck_runs() == []
    engine_db.expire_all()
    row = engine_db.get(Run, run_id)
    assert (row.status, row.status_reason) == (RunStatus.RUNNING, None)


# --- max duration ------------------------------------------------------------


@pytest.mark.usefixtures("_caps")
async def test_a_running_run_past_the_cap_fails_and_its_job_is_stopped(
    engine_db: Session, stopped: list[uuid.UUID]
) -> None:
    run_id = _run(engine_db, status=RunStatus.RUNNING, started_age=3600, claimed=True)
    _worker(engine_db)

    callbacks = await reconcile.sweep_stuck_runs()

    assert [cb.payload["run_id"] for cb in callbacks] == [str(run_id)]
    assert stopped == [run_id]
    engine_db.expire_all()
    row = engine_db.get(Run, run_id)
    assert (row.status, row.status_reason) == (RunStatus.FAILED, REASON_TIMED_OUT)


@pytest.mark.usefixtures("_caps")
async def test_a_running_run_within_the_cap_or_without_started_at_is_left_alone(
    engine_db: Session,
) -> None:
    young = _run(engine_db, status=RunStatus.RUNNING, started_age=1)
    unstarted = _run(engine_db, status=RunStatus.RUNNING, created_age=3600)

    assert await reconcile.sweep_stuck_runs() == []
    assert _status(engine_db, young) == RunStatus.RUNNING
    assert _status(engine_db, unstarted) == RunStatus.RUNNING


@pytest.mark.usefixtures("_caps")
async def test_a_stop_failure_for_one_run_does_not_drop_the_others(
    engine_db: Session,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    id_a = _run(engine_db, status=RunStatus.RUNNING, started_age=3600)
    id_b = _run(engine_db, status=RunStatus.RUNNING, started_age=3600)
    stopped: list[uuid.UUID] = []

    async def _flaky_stop(run_id: uuid.UUID) -> None:
        stopped.append(run_id)
        if run_id == id_a:
            msg = "backend unreachable"
            raise RuntimeError(msg)

    monkeypatch.setattr(reconcile, "stop_job", _flaky_stop)

    callbacks = await reconcile.sweep_stuck_runs()

    assert {cb.payload["run_id"] for cb in callbacks} == {str(id_a), str(id_b)}
    assert set(stopped) == {id_a, id_b}
    failures = [r for r in caplog.records if r.levelname == "WARNING" and r.exc_info]
    assert [str(id_a) in r.getMessage() for r in failures] == [True]


@pytest.mark.usefixtures("_caps")
async def test_a_run_deleted_mid_sweep_is_skipped_and_the_others_still_settle(
    engine_db: Session,
    stopped: list[uuid.UUID],
    before_transition: list[Callable[[uuid.UUID], None]],
) -> None:
    doomed = _run(engine_db, status=RunStatus.RUNNING, started_age=3600)
    survivor = _run(engine_db, status=RunStatus.RUNNING, started_age=3600)

    def _delete(run_id: uuid.UUID) -> None:
        if run_id == doomed:
            with new_session() as other:
                other.delete(other.get(Run, doomed))
                other.commit()

    before_transition.append(_delete)

    callbacks = await reconcile.sweep_stuck_runs()

    assert [cb.payload["run_id"] for cb in callbacks] == [str(survivor)]
    assert stopped == [survivor]
    engine_db.expire_all()
    row = engine_db.get(Run, survivor)
    assert (row.status, row.status_reason) == (RunStatus.FAILED, REASON_TIMED_OUT)
    assert engine_db.get(Run, doomed) is None


@pytest.mark.usefixtures("_caps", "stopped")
async def test_a_settled_run_is_not_swept_twice(engine_db: Session) -> None:
    _run(engine_db, status=RunStatus.RUNNING, started_age=3600)

    assert len(await reconcile.sweep_stuck_runs()) == 1
    assert await reconcile.sweep_stuck_runs() == []


@pytest.mark.usefixtures("_caps")
async def test_one_sweep_settles_aged_queued_and_over_long_running_runs_together(
    engine_db: Session, stopped: list[uuid.UUID]
) -> None:
    queued = [_run(engine_db, status=RunStatus.QUEUED, created_age=3600) for _ in "ab"]
    running = [
        _run(engine_db, status=RunStatus.RUNNING, started_age=3600) for _ in "ab"
    ]

    callbacks = await reconcile.sweep_stuck_runs()

    run_ids = [cb.payload["run_id"] for cb in callbacks]
    assert sorted(run_ids) == sorted(str(i) for i in queued + running)
    assert set(stopped) == set(running)
    assert len(stopped) == len(running)
    engine_db.expire_all()
    for run_id, reason in [(i, REASON_NO_WORKER) for i in queued] + [
        (i, REASON_TIMED_OUT) for i in running
    ]:
        row = engine_db.get(Run, run_id)
        assert (row.status, row.status_reason) == (RunStatus.FAILED, reason)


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
    """A one-entry backends file syncs into a single slurm-ssh row, and the
    boot syncs exactly that row."""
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
        infra={"redis_url": "redis://localhost:6379/0", "ratelimit_enabled": False},
        runs={"backends_file": str(backends_path)},
    )
    cache_module.service.install(SimpleNamespace(ping=lambda: True))
    install_fake_backend(FakeComputeBackend())

    app = create_app(worker_factory=IdleWorker, serve_file_host=False)
    with TestClient(app):
        assert _active_backend_names() == {"cluster"}

    with new_session() as db:
        row = db.scalars(
            select(ComputeBackendRow).where(ComputeBackendRow.name == "cluster")
        ).one()
        assert row.type == BackendType.SLURM_SSH
        assert row.is_active is True


def test_lifespan_server_boot_with_no_backends_file_deactivates_stale_rows(
    engine_db: Session,
    monkeypatch: pytest.MonkeyPatch,
    fake_session_store,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """No backends file on disk still calls `sync_backends(db, [])`, so a row
    from a previous boot's file deactivates instead of lingering active, and
    no backend stays active."""
    monkeypatch.setattr(boot, "check_server_infrastructure", lambda _settings: None)
    settings_override(
        infra={"redis_url": "redis://localhost:6379/0", "ratelimit_enabled": False}
    )
    assert settings_module.settings.runs_enabled is False
    with new_session() as db:
        db.add(ComputeBackendRow(name="stale", type=BackendType.SLURM_SSH))
        db.commit()
    cache_module.service.install(SimpleNamespace(ping=lambda: True))

    app = create_app(worker_factory=IdleWorker, serve_file_host=False)
    with caplog.at_level(logging.INFO, logger=boot.__name__), TestClient(app):
        assert _active_backend_names() == set()
    assert "No compute backends configured" in caplog.text

    with new_session() as db:
        row = db.scalars(
            select(ComputeBackendRow).where(ComputeBackendRow.name == "stale")
        ).one()
        assert row.is_active is False


def test_lifespan_server_boot_with_exec_runtime_syncs_the_local_sentinel(
    engine_db: Session,
    monkeypatch: pytest.MonkeyPatch,
    fake_session_store,
) -> None:
    """A configured exec runtime alone syncs the `local` backend row in server mode."""
    monkeypatch.setattr(boot, "check_server_infrastructure", lambda _settings: None)
    settings_override(
        infra={"redis_url": "redis://localhost:6379/0", "ratelimit_enabled": False},
        runs={"exec_runtime": "unsafe-process"},
    )
    cache_module.service.install(SimpleNamespace(ping=lambda: True))

    app = create_app(worker_factory=IdleWorker, serve_file_host=False)
    with TestClient(app):
        assert _active_backend_names() == {LOCAL_BACKEND_NAME}

    with new_session() as db:
        row = db.scalars(
            select(ComputeBackendRow).where(
                ComputeBackendRow.name == LOCAL_BACKEND_NAME
            )
        ).one()
        assert row.type == BackendType.LOCAL
        assert row.is_active is True


def test_lifespan_server_boot_deactivates_the_local_sentinel_once_exec_runtime_disabled(
    engine_db: Session,
    monkeypatch: pytest.MonkeyPatch,
    fake_session_store,
) -> None:
    """Turning the exec runtime off retires the sentinel row."""
    monkeypatch.setattr(boot, "check_server_infrastructure", lambda _settings: None)
    settings_override(
        infra={"redis_url": "redis://localhost:6379/0", "ratelimit_enabled": False},
        runs={"exec_runtime": "unsafe-process"},
    )
    cache_module.service.install(SimpleNamespace(ping=lambda: True))

    with TestClient(create_app(worker_factory=IdleWorker, serve_file_host=False)):
        pass

    settings_override(runs={"exec_runtime": "disabled"})
    assert settings_module.settings.runs_enabled is False

    with TestClient(create_app(worker_factory=IdleWorker, serve_file_host=False)):
        pass

    with new_session() as db:
        row = db.scalars(
            select(ComputeBackendRow).where(
                ComputeBackendRow.name == LOCAL_BACKEND_NAME
            )
        ).one()
        assert row.is_active is False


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
        infra={"redis_url": "redis://localhost:6379/0", "ratelimit_enabled": False},
        runs={
            "exec_runtime": "unsafe-process",
            "local_enabled": False,
            "backends_file": str(backends_path),
        },
    )
    cache_module.service.install(SimpleNamespace(ping=lambda: True))
    recorder = record_callbacks()
    run_id = _run(engine_db, status=RunStatus.QUEUED)
    local = ComputeBackendRow(name=LOCAL_BACKEND_NAME, type=BackendType.LOCAL)
    engine_db.add(local)
    engine_db.flush()
    engine_db.get(Run, run_id).backend_id = local.id
    engine_db.commit()

    with TestClient(create_app(worker_factory=IdleWorker)):
        assert _active_backend_names() == {"cluster"}

    engine_db.expire_all()
    run = engine_db.get(Run, run_id)
    assert run.status is RunStatus.FAILED
    assert "PYPSA_APP_RUNS_LOCAL_ENABLED" in run.status_reason
    assert engine_db.get(ComputeBackendRow, local.id).is_active is False
    assert [p.payload["run_id"] for p in recorder.awaited] == [str(run_id)]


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
        infra={"redis_url": "redis://localhost:6379/0", "ratelimit_enabled": False},
        runs={"backends_file": str(missing_path)},
    )
    cache_module.service.install(SimpleNamespace(ping=lambda: True))

    app = create_app(worker_factory=IdleWorker, serve_file_host=False)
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

        app = create_app(worker_factory=IdleWorker, serve_file_host=False)
        with (
            pytest.raises(RuntimeError, match="PYPSA_APP_RUNS_EXEC_RUNTIME"),
            TestClient(app),
        ):
            pass

    def test_lifespan_local_boot_with_a_backends_file_syncs_sentinel_and_slurm_ssh(
        self, engine_db: Session, tmp_path: Path
    ) -> None:
        """Local mode's sentinel and a file-configured slurm-ssh backend are not
        mutually exclusive, both sync as active rows."""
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
        settings_override(runs={"backends_file": str(backends_path)})

        app = create_app(worker_factory=IdleWorker, serve_file_host=False)
        with TestClient(app):
            assert _active_backend_names() == {"local", "cluster"}

    def test_lifespan_local_boot_with_a_malformed_backends_file_refuses_to_boot(
        self, engine_db: Session, tmp_path: Path
    ) -> None:
        """A malformed backends file fails boot the same way a bad setting does,
        local mode included even though its own sentinel needs no file at all."""
        backends_path = tmp_path / "backends.yaml"
        backends_path.write_text("not-a-backends-document: true\n")
        settings_override(runs={"backends_file": str(backends_path)})

        app = create_app(worker_factory=IdleWorker, serve_file_host=False)
        with pytest.raises(UnavailableError, match="backends"), TestClient(app):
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
        infra={"redis_url": "redis://localhost:6379/0", "ratelimit_enabled": False},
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
    local = ComputeBackendRow(name=LOCAL_BACKEND_NAME, type=BackendType.LOCAL)
    engine_db.add(local)
    engine_db.flush()
    engine_db.get(Run, run_id).backend_id = local.id
    engine_db.commit()

    with TestClient(create_app(worker_factory=IdleWorker, serve_file_host=False)):
        pass

    engine_db.expire_all()
    assert engine_db.get(Run, run_id).status is RunStatus.FAILED
    assert fake.cancelled == [str(run_id)]


def test_lifespan_server_boot_with_local_off_sends_boot_callbacks_concurrently(
    engine_db: Session,
    monkeypatch: pytest.MonkeyPatch,
    fake_session_store,
    tmp_path: Path,
) -> None:
    """The callbacks of runs failed at boot go out together, so a slow endpoint
    delays readiness by one request, not one per run."""
    monkeypatch.setattr(boot, "check_server_infrastructure", lambda _settings: None)
    backends_path = tmp_path / "backends.yaml"
    backends_path.write_text(
        "backends:\n  - {name: cluster, type: slurm-ssh, host: cluster.invalid}\n"
    )
    settings_override(
        infra={"redis_url": "redis://localhost:6379/0", "ratelimit_enabled": False},
        runs={
            "exec_runtime": "unsafe-process",
            "local_enabled": False,
            "backends_file": str(backends_path),
        },
    )
    cache_module.service.install(SimpleNamespace(ping=lambda: True))
    in_flight = peak = 0

    class SlowSender(RecordingSender):
        async def send_async(self, pending: PendingCallback) -> None:
            nonlocal in_flight, peak
            in_flight += 1
            peak = max(peak, in_flight)
            await asyncio.sleep(0)
            in_flight -= 1
            await super().send_async(pending)

    recorder = SlowSender()
    callback.sender.install(recorder)
    local = ComputeBackendRow(name=LOCAL_BACKEND_NAME, type=BackendType.LOCAL)
    engine_db.add(local)
    engine_db.flush()
    run_ids = [_run(engine_db, status=RunStatus.QUEUED) for _ in range(3)]
    for run_id in run_ids:
        engine_db.get(Run, run_id).backend_id = local.id
    engine_db.commit()

    with TestClient(create_app(worker_factory=IdleWorker, serve_file_host=False)):
        pass

    assert len(recorder.awaited) == len(run_ids)
    assert peak == len(run_ids)
