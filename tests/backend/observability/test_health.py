"""The deep health endpoint, one check per dependency rather than one blob.

`check_health` is driven with fake probes, no patching. `boot.install_health_probes`
is checked through the app builders, and `/health` over `TestClient` with the
probes swapped. Each concrete probe is tested beside its subject.
"""

import asyncio
import logging
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend import boot
from pypsa_app.backend.boot import WorkerProbe
from pypsa_app.backend.cache import CacheProbe
from pypsa_app.backend.database import DatabaseProbe, new_session, session_factory
from pypsa_app.backend.jobs import liveness
from pypsa_app.backend.main import create_app
from pypsa_app.backend.models import Instance
from pypsa_app.backend.observability import health as health_module
from pypsa_app.backend.observability.health import (
    SkippedProbe,
    unconfined,
    unhealthy,
)
from pypsa_app.backend.services.runs.compute.local import (
    LocalExecutorProbe,
    build_local_exec,
)
from pypsa_app.backend.services.runs.exec_host import ExecHostHealthProbe
from pypsa_app.worker.tick import ReconcileProbe
from tests.support.app import LOCAL_BASE_URL, build
from tests.support.app import build_authenticated as _build_authenticated
from tests.support.fakes.probe import FakeProbe
from tests.support.pixi import write_fake_pixi
from tests.support.settings import merged, settings_override
from tests.support.worker import IdleWorker

EXEC_HOST_URL = "http://exec-host:8000"
PROBE_NAMES = [
    "database",
    "cache",
    "worker",
    "exec_host",
    "local_executor",
    "reconcile",
    "settings",
]


@pytest.fixture(autouse=True)
def _isolated_database(tmp_path: Path) -> None:
    """Point the database probe at a private sqlite file."""
    settings_override(app={"data_dir": str(tmp_path)})


def build_authenticated(**overrides: object) -> Any:
    """The server-mode build keeps the private sqlite file, not the postgres URL."""
    sqlite_url = settings_module.current().infra.database_url
    return _build_authenticated(
        **merged({"infra": {"database_url": sqlite_url}}, overrides)
    )


def _with_backend(tmp_path: Path, **overrides: object) -> Any:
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
    return build_authenticated(runs={"backends_file": str(backends_path)}, **overrides)


async def _report(*probes: FakeProbe) -> health_module.HealthReport:
    return await health_module.check_health(probes, version="1.2.3", mode="server")


def _probe_names(app: Any) -> list[str]:
    return [probe.name for probe in app.state.health_probes]


# --- check_health ---------------------------------------------------------------


async def test_check_health_lists_checks_in_probe_order_and_echoes_version_mode() -> (
    None
):
    report = await _report(FakeProbe("zeta"), FakeProbe("alpha"), FakeProbe("middle"))

    assert list(report["checks"]) == ["zeta", "alpha", "middle"]
    assert report["version"] == "1.2.3"
    assert report["mode"] == "server"


@pytest.mark.parametrize(
    ("database", "cache", "status"),
    [
        (None, None, "healthy"),
        (unhealthy("down"), None, "unhealthy"),
        (None, unhealthy("redis"), "degraded"),
    ],
    ids=["all-healthy", "database-unhealthy", "other-unhealthy"],
)
async def test_check_health_status_follows_the_unhealthy_probes(
    database: Any, cache: Any, status: str
) -> None:
    report = await _report(FakeProbe("database", database), FakeProbe("cache", cache))

    assert report["status"] == status


async def test_check_health_skipped_and_unconfined_do_not_degrade() -> None:
    report = await _report(
        FakeProbe("database"),
        SkippedProbe("worker"),
        FakeProbe("exec_host", unconfined("unsafe-process")),
    )

    assert report["status"] == "healthy"
    assert report["checks"]["worker"] == {"status": "skipped", "detail": ""}


async def test_check_health_runs_probes_concurrently() -> None:
    delay = 0.3

    started = time.monotonic()
    await _report(
        FakeProbe("a", delay=delay),
        FakeProbe("b", delay=delay),
        FakeProbe("c", delay=delay),
    )
    elapsed = time.monotonic() - started

    assert elapsed < delay * 1.8, elapsed


async def test_check_health_probe_over_budget_is_unhealthy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(health_module, "PROBE_TIMEOUT", 0.05)

    report = await _report(FakeProbe("slow", delay=1.0))

    assert report["checks"]["slow"]["status"] == "unhealthy"
    assert "no answer within" in report["checks"]["slow"]["detail"]


async def test_check_health_raising_probe_logs_its_message_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    report = await _report(FakeProbe("boom", error=RuntimeError("kaput")))

    assert report["checks"]["boom"] == {
        "status": "unhealthy",
        "detail": "check failed",
    }
    assert report["status"] == "degraded"
    [record] = [r for r in caplog.records if r.name == health_module.__name__]
    assert record.levelno == logging.WARNING
    assert "boom" in record.getMessage()
    assert "kaput" in caplog.text


# --- SharedHealth -------------------------------------------------------------


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """A hand-moved `time.monotonic`.

    The event loop reads it too, so a test using this must not wait on a timer.
    """
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(health_module.time, "monotonic", lambda: clock.now)
    return clock


async def test_concurrent_callers_share_one_probe_round() -> None:
    shared = health_module.SharedHealth()
    probes = [FakeProbe("database", delay=0.01), FakeProbe("cache", delay=0.01)]

    reports = await asyncio.gather(
        *(shared.report(lambda: _report(*probes)) for _ in range(20))
    )

    assert [probe.calls for probe in probes] == [1, 1]
    assert all(report == reports[0] for report in reports)


async def test_a_report_is_shared_for_the_ttl_after_it_completes(
    clock: SimpleNamespace,
) -> None:
    shared = health_module.SharedHealth()
    probe = FakeProbe("database")

    async def slow_round() -> health_module.HealthReport:
        report = await _report(probe)
        clock.now += 10.0
        return report

    await shared.report(slow_round)
    clock.now += 2.9
    await shared.report(slow_round)
    assert probe.calls == 1

    clock.now += 0.1
    await shared.report(slow_round)
    assert probe.calls == 2


async def test_a_cancelled_first_caller_does_not_fail_the_waiters() -> None:
    shared = health_module.SharedHealth()
    probe = FakeProbe("database", delay=0.01)
    callers = [
        asyncio.create_task(shared.report(lambda: _report(probe))) for _ in range(3)
    ]
    await probe.started.wait()

    callers[0].cancel()
    first, *reports = await asyncio.gather(*callers, return_exceptions=True)

    assert isinstance(first, asyncio.CancelledError)
    assert [report["status"] for report in reports] == ["healthy", "healthy"]
    assert probe.calls == 2


# --- /health ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("database", "cache", "code", "status"),
    [
        (unhealthy("connection refused"), None, 503, "unhealthy"),
        (None, unhealthy("redis"), 200, "degraded"),
    ],
    ids=["database-down", "cache-down"],
)
def test_health_route_answers_503_on_unhealthy_database_200_degraded_otherwise(
    database: Any, cache: Any, code: int, status: str
) -> None:
    app = build()
    app.state.health_probes = [
        FakeProbe("database", database),
        FakeProbe("cache", cache),
    ]

    response = TestClient(app, base_url=LOCAL_BASE_URL).get("/health")

    assert response.status_code == code
    body = response.json()
    assert body["status"] == status
    if database is not None:
        assert body["checks"]["database"]["status"] == "unhealthy"


def test_health_logs_a_database_error_and_answers_without_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def refuse() -> None:
        msg = "distinctive-connect-failure"
        raise RuntimeError(msg)

    app = build()
    app.state.health_probes = [DatabaseProbe()]
    session_factory.install(sessionmaker(create_engine("sqlite://", creator=refuse)))

    response = TestClient(app, base_url=LOCAL_BASE_URL).get("/health")

    assert response.status_code == 503
    assert response.json()["checks"]["database"] == {
        "status": "unhealthy",
        "detail": "database unreachable",
    }
    assert "distinctive-connect-failure" not in response.text
    assert "distinctive-connect-failure" in caplog.text


def test_health_names_a_dropped_setting_without_its_value() -> None:
    app = build()
    settings_module.install_layered({"app.default_model": "stored-nope"}, at_boot=True)
    app.state.health_probes = [
        p for p in app.state.health_probes if p.name == "settings"
    ]

    response = TestClient(app, base_url=LOCAL_BASE_URL).get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "degraded"
    assert response.json()["checks"]["settings"] == {
        "status": "unhealthy",
        "detail": "app.default_model",
    }
    assert "stored-nope" not in response.text


def test_health_route_serves_a_cached_unhealthy_report_as_503() -> None:
    app = build()
    probe = FakeProbe("database", unhealthy("down"))
    app.state.health_probes = [probe]
    client = TestClient(app, base_url=LOCAL_BASE_URL)

    client.get("/health")
    response = client.get("/health")

    assert response.status_code == 503
    assert response.json()["status"] == "unhealthy"
    assert probe.calls == 1


def test_two_apps_do_not_share_a_health_report() -> None:
    first, second = build(), build()
    first.state.health_probes = [FakeProbe("database", unhealthy("down"))]
    second.state.health_probes = [FakeProbe("database")]

    statuses = [
        TestClient(app, base_url=LOCAL_BASE_URL).get("/health").status_code
        for app in (first, second)
    ]

    assert statuses == [503, 200]


# --- install_health_probes ------------------------------------------------------


def test_local_build_assembles_probes() -> None:
    app = build()

    probes = {probe.name: probe for probe in app.state.health_probes}
    assert _probe_names(app) == PROBE_NAMES
    assert isinstance(probes["database"], DatabaseProbe)
    assert isinstance(probes["cache"], CacheProbe)
    assert isinstance(probes["worker"], WorkerProbe)
    assert isinstance(probes["exec_host"], SkippedProbe)
    assert isinstance(probes["local_executor"], LocalExecutorProbe)
    assert isinstance(probes["reconcile"], ReconcileProbe)
    assert probes["worker"]._kinds == ("run", "task", "turn", "io")


def test_server_build_skips_exec_host_local_executor_and_reconcile() -> None:
    app = build_authenticated()

    probes = {probe.name: probe for probe in app.state.health_probes}
    assert _probe_names(app) == PROBE_NAMES
    assert isinstance(probes["worker"], WorkerProbe)
    assert probes["worker"]._kinds == ("task", "turn", "io")
    for name in ("exec_host", "local_executor", "reconcile"):
        assert isinstance(probes[name], SkippedProbe)
    assert app.state.worker is None


def test_server_build_with_backends_probes_worker(tmp_path: Path) -> None:
    app = _with_backend(tmp_path)

    probes = {probe.name: probe for probe in app.state.health_probes}
    assert isinstance(probes["worker"], WorkerProbe)
    assert probes["worker"]._kinds == ("run", "task", "turn", "io")
    assert isinstance(probes["reconcile"], SkippedProbe)


def test_server_build_with_an_exec_host_probes_it() -> None:
    app = build_authenticated(
        runs={
            "exec_runtime": "unsafe-process",
            "exec_host_url": EXEC_HOST_URL,
            "exec_host_secret": "s" * 16,
        }
    )

    probes = {probe.name: probe for probe in app.state.health_probes}
    assert isinstance(probes["exec_host"], ExecHostHealthProbe)
    assert probes["worker"]._kinds == ("run", "task", "turn", "io")


@pytest.mark.parametrize(
    "runs",
    [
        {"worker_turns": 0, "worker_kinds": "run,task,turn,io"},
        {"worker_kinds": "task,io"},
    ],
    ids=["disabled-kind", "kind-outside-worker-kinds"],
)
def test_a_kind_the_workers_do_not_run_is_not_demanded_of_them(
    runs: dict[str, object],
) -> None:
    app = build_authenticated(runs=runs)

    assert {p.name: p for p in app.state.health_probes}["worker"]._kinds == (
        "task",
        "io",
    )


# --- real probes, local smoke ---------------------------------------------------


class TestLocalSmoke:
    """Local mode, which has no postgres leg."""

    @pytest.fixture
    def settings_overrides(self, tmp_path: Path) -> dict[str, object]:
        return {"mode": "local", "runs": {"pixi_path": str(write_fake_pixi(tmp_path))}}

    def test_local_health_over_real_probes(self, engine_db) -> None:
        app = create_app(worker_factory=IdleWorker, require_local_token=False)

        with TestClient(app, base_url=LOCAL_BASE_URL) as client:
            response = client.get("/health")

        assert response.status_code == 200
        body = response.json()
        assert body["mode"] == "local"
        checks = body["checks"]
        assert checks["database"] == {"status": "healthy", "detail": ""}
        assert checks["cache"] == {"status": "healthy", "detail": "memory"}
        assert "prefect" not in checks
        assert checks["worker"] == {"status": "healthy", "detail": "in-process"}
        assert checks["exec_host"] == {"status": "skipped", "detail": ""}
        assert checks["local_executor"] == {
            "status": "unconfined",
            "detail": "no sandbox",
        }
        assert checks["reconcile"]["status"] == "healthy"
        assert checks["settings"] == {"status": "healthy", "detail": ""}
        assert body["status"] == "healthy"


# --- LocalExecutorProbe ---------------------------------------------------------


async def test_local_executor_probe_reads_the_seam_at_check_time() -> None:
    seams: list[Any] = [build_local_exec(settings_override(mode="local"))]
    probe = LocalExecutorProbe(lambda: seams[0])

    assert await probe.check() == unconfined("no sandbox")
    seams[0] = build_local_exec(settings_override(mode="local"))
    assert await probe.check() == unconfined("no sandbox")


async def test_local_executor_probe_without_a_seam_fails_loudly() -> None:
    app = build()
    probe = LocalExecutorProbe(lambda: app.state.local_exec)

    with pytest.raises(AttributeError):
        await probe.check()


# --- WorkerProbe ----------------------------------------------------------------


async def test_local_worker_probe_follows_the_loop_task() -> None:
    stop = asyncio.Event()
    task = asyncio.create_task(stop.wait())
    running = WorkerProbe(local_task=lambda: task, kinds=("task",))

    assert (await running.check())["status"] == "healthy"

    stop.set()
    await task

    assert await running.check() == {
        "status": "unhealthy",
        "detail": "worker loop stopped",
    }
    assert (await WorkerProbe(local_task=lambda: None, kinds=("task",)).check())[
        "status"
    ] == "unhealthy"


async def test_local_worker_probe_reports_a_crashed_loop() -> None:
    async def crash() -> None:
        msg = "loop broke"
        raise RuntimeError(msg)

    task = asyncio.create_task(crash())
    await asyncio.gather(task, return_exceptions=True)

    check = await WorkerProbe(local_task=lambda: task, kinds=("task",)).check()

    assert check == {"status": "unhealthy", "detail": "worker loop crashed"}


async def test_server_worker_probe_needs_a_live_worker_per_kind(engine_db) -> None:
    build_authenticated()
    probe = WorkerProbe(local_task=lambda: None, kinds=("run", "task"))

    assert await probe.check() == {
        "status": "unhealthy",
        "detail": "no live worker serves run",
    }

    liveness.register(["task"])
    assert await probe.check() == {
        "status": "unhealthy",
        "detail": "no live worker serves run",
    }

    liveness.register(["run", "task"])
    assert await probe.check() == {"status": "healthy", "detail": "run,task"}
    assert (await WorkerProbe(local_task=lambda: None, kinds=("task",)).check())[
        "status"
    ] == "healthy"


async def test_server_instance_registers_without_kinds(engine_db) -> None:
    build_authenticated()
    heartbeat = boot._start_liveness(())
    try:
        with new_session() as db:
            row = db.get(Instance, liveness.current_instance_id())
            assert row is not None
            assert row.kinds == ","
            assert not liveness.live_worker_exists(db, "run")
    finally:
        await boot._stop_liveness(heartbeat)
