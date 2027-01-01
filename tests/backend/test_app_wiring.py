"""What create_app actually assembles, for each shape of deployment.

Until create_app existed no test could import the app at all, so the router
set and the middleware order were only ever exercised in production. These
build the real thing.
"""

import json
import logging
import os
import socket
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend import boot, infrastructure, spa
from pypsa_app.backend.api.no_store import NO_STORE
from pypsa_app.backend.database import new_session
from pypsa_app.backend.jobs import liveness, nudge
from pypsa_app.backend.jobs.nudge import MemoryJobNudge
from pypsa_app.backend.main import create_app
from pypsa_app.backend.models import Instance, User, UserRole, UserStatus
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.assistant.session_log import MemorySessionLog
from pypsa_app.backend.settings import API_V1_PREFIX, Settings
from pypsa_app.backend.workdir.paths import projects_dir, store_dir
from pypsa_app.worker.loop import Worker
from runner._sitesweep import HUB_OWNED_MARKER
from tests.support.agent_llm import forbid_http
from tests.support.app import (
    LOCAL_BASE_URL,
    POSTGRES_URL,
    REDIS_URL,
    VERSION_PATH,
    build,
    build_authenticated,
    paths,
)
from tests.support.fakes.fakellm_endpoint import FakeEndpoint
from tests.support.schema import install_schema
from tests.support.settings import (
    BUCKET_ENV,
    EXEC_HOST_SETTINGS,
    ONE_BACKEND,
    merged,
    settings_override,
)
from tests.support.users import GOOD_PASSWORD, add_user, authenticate_as
from tests.support.waiting import wait_for
from tests.support.worker import IdleWorker


@pytest.fixture(autouse=True)
def _no_network(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No test here reaches a provider, any `httpx` client raises, except the
    tests that ask for the in-process `fakellm_endpoint`."""
    if "fakellm_endpoint" not in request.fixturenames:
        forbid_http(monkeypatch)


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    """The lifespan tests run local mode, which has no postgres leg; the server
    ones switch mode in their body over the same sqlite database."""
    return {"mode": "local"}


def test_main_has_no_module_level_app() -> None:
    """Importing main builds nothing; uvicorn runs the factory instead."""
    with pytest.raises(ImportError):
        from pypsa_app.backend.main import app

    app = create_app(require_local_token=False)

    assert isinstance(app, FastAPI)
    networks = f"{API_V1_PREFIX}/projects/{{project_id}}/networks"
    assert f"{networks}/upload" in paths(app)
    assert f"{networks}/upload-url" not in paths(app)
    assert f"{API_V1_PREFIX}/networks/" not in paths(app)


@pytest.mark.parametrize("path", ["reports", "maps"])
def test_the_per_kind_document_routes_are_gone(path: str) -> None:
    """Reports and maps are served by the document routes only."""
    response = TestClient(build(), base_url=LOCAL_BASE_URL).get(
        f"{API_V1_PREFIX}/{path}"
    )

    assert response.status_code == 404


def test_api_responses_are_not_cacheable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Cloudflare caches a .csv URL by extension and would replay it to anyone.
    # The /assets mount needs a directory, which a checkout without a build lacks.
    (tmp_path / "assets").mkdir()
    monkeypatch.setattr(spa, "SPA_DIR", tmp_path)
    client = TestClient(build(), base_url=LOCAL_BASE_URL)

    api = client.get(f"{API_V1_PREFIX}/nope/data.csv")
    asset = client.get("/assets/missing.csv")

    assert api.status_code == 404
    assert api.headers["cache-control"] == NO_STORE
    assert "no-store" not in asset.headers.get("cache-control", "")


REGISTER_PATH = f"{API_V1_PREFIX}/projects/register"
BROWSE_PATH = f"{API_V1_PREFIX}/projects/browse"
OPEN_FILE_PATH = f"{API_V1_PREFIX}/projects/open-file"


def test_the_workflow_path_is_read_only() -> None:
    """A project's workflow is filled from its template, so no route requests it."""
    path = f"{API_V1_PREFIX}/projects/{{project_id}}/workflow"
    item = build().openapi()["paths"][path]

    assert set(item) == {"get"}


STORE_PATH = f"{API_V1_PREFIX}/store/pointers/{{name}}"
NETWORKS = f"{API_V1_PREFIX}/projects/{{project_id}}/networks"
# What every deployment serves.
COMMON = {"/", "/health", f"{NETWORKS}/detail", f"{NETWORKS}/map", f"{NETWORKS}/export"}


def _groups(mounted: set[str]) -> set[str]:
    """The optional route groups of `mounted`."""
    prefixes = ("auth", "admin", "runs", "store")
    return {
        prefix
        for prefix in prefixes
        if any(p.startswith(f"{API_V1_PREFIX}/{prefix}/") for p in mounted)
    }


def test_a_local_app_serves_one_user_on_their_own_files() -> None:
    """Registration is local only, and local mode has no one to sign in or admin."""
    app = build(mode="local")
    ordered = list(app.openapi()["paths"])

    assert set(ordered) >= COMMON | {REGISTER_PATH, BROWSE_PATH, OPEN_FILE_PATH}
    assert _groups(set(ordered)) == {"runs"}
    # `/{project_id}` would swallow `/browse` as a bad UUID.
    assert ordered.index(BROWSE_PATH) < ordered.index(
        f"{API_V1_PREFIX}/projects/{{project_id}}"
    )


def test_a_server_app_serves_the_server_routes(
    tmp_path: Path,
) -> None:
    plain = paths(build_authenticated(app={"data_dir": str(tmp_path)}))

    assert plain >= COMMON | {STORE_PATH}
    assert not {REGISTER_PATH, BROWSE_PATH, OPEN_FILE_PATH} & plain
    # Runs are off here, and their routes are still there to say so.
    assert _groups(plain) == {"auth", "admin", "runs", "store"}


@pytest.mark.parametrize("route", ["login", "callback"])
def test_a_server_app_answers_404_on_the_single_sign_on_routes(route: str) -> None:
    """Sent as requests, since a path missing from the schema can still be served."""
    res = TestClient(build_authenticated()).get(
        f"{API_V1_PREFIX}/auth/oidc/{route}",
        headers={"Accept": "application/json"},
        follow_redirects=False,
    )

    assert res.status_code == 404


def test_local_health_reports_memory_cache() -> None:
    """Local health never dials Redis; the cache is in-memory by definition."""
    # No `with`, so the lifespan (and its migrations) never runs.
    body = TestClient(build(), base_url=LOCAL_BASE_URL).get("/health").json()

    assert body["mode"] == "local"
    assert body["checks"]["cache"] == {"status": "healthy", "detail": "memory"}


def test_server_health_reports_server_mode_and_redis() -> None:
    body = TestClient(build_authenticated()).get("/health").json()

    assert body["mode"] == "server"
    assert body["checks"]["cache"]["detail"] == "redis"


AGENT_LLM_PATH = f"{API_V1_PREFIX}/settings/agent-llm"


def _migrate(tmp_path: Path, mode: str = "local", **overrides: object) -> None:
    """Point the installed settings at a fresh sqlite file and migrate it.

    The version route reads the module-global settings and session.
    """
    if mode == "server":
        overrides = merged(
            overrides, {"infra": {"database_url": f"sqlite:///{tmp_path}/test.db"}}
        )
    settings_override(
        **merged({"mode": mode, "app": {"data_dir": str(tmp_path)}}, overrides)
    )
    install_schema()


def test_version_agent_flags_flip_after_a_settings_put(
    fakellm_endpoint: FakeEndpoint, tmp_path: Path
) -> None:
    """Local capability is per-request, so a saved LLM config takes immediately."""
    _migrate(tmp_path)
    fakellm_endpoint.models = [{"id": "gpt-4o"}]
    # The PUT below needs SYSTEM_MANAGE, resolved from the auth-disabled
    # synthetic admin normally provisioned by ensure_system_user, which this
    # build() never runs (no lifespan) and which would need the real
    # data_dir anyway, so seed the admin row directly instead.
    with new_session() as db:
        db.add(User(username="system", role=UserRole.ADMIN, status=UserStatus.ACTIVE))
        db.commit()
    client = TestClient(build(), base_url=LOCAL_BASE_URL)

    before = client.get(VERSION_PATH).json()
    assert before["agent"] == "unconfigured"
    assert before["node_models"] == {}

    put_res = client.put(
        AGENT_LLM_PATH, json={"api_key": "sk-test", "base_url": fakellm_endpoint.url}
    )
    assert put_res.status_code == 200, put_res.text

    after = client.get(VERSION_PATH).json()
    assert after["agent"] == "ready"
    assert after["node_models"]["chat"] == "gpt-4o"


def test_create_app_installs_the_settings_it_was_given() -> None:
    given = Settings()

    create_app(given, require_local_token=False)

    assert settings_module.current() is given


def test_local_lifespan_runs_the_worker_loop_and_stops_it(engine_db) -> None:
    """The worker loop serves under the lifespan, `/health` reads it, stop ends it."""
    app = create_app(require_local_token=False)

    with TestClient(app, base_url=LOCAL_BASE_URL) as client:
        task = app.state.worker_task
        assert task is not None
        assert not task.done()
        assert app.state.worker.capped == settings_module.settings.worker_kind_set
        assert app.state.worker.kinds == {
            "run",
            "settle",
            "reconcile",
            "turn",
            "wake",
            "publish",
            "delivery",
            "stop",
            "meter",
            "email",
            "archive_log",
        }
        checks = client.get("/health").json()["checks"]
        assert checks["worker"]["status"] == "healthy"
        assert checks["reconcile"]["status"] == "healthy"
        assert checks["settings"]["status"] == "healthy"
        assert "prefect" not in checks

        job_nudge = app.state.job_nudge
        assert isinstance(job_nudge, MemoryJobNudge)
        assert nudge.current() is job_nudge
        assert app.state.worker._nudge is job_nudge

        # The in-process worker claims as this instance, so its row carries the kinds.
        with new_session() as db:
            row = db.get(Instance, liveness.current_instance_id())
            assert row is not None
            kinds = sorted(app.state.worker.capped)
            assert row.kinds == "," + "".join(f"{k}," for k in kinds)
            for kind in ("run", "task", "turn", "io"):
                assert liveness.live_worker_exists(db, kind)
            assert kinds == ["io", "run", "task", "turn"]

    assert task.done()
    assert task.exception() is None


LOCAL_STOP_ORDER = [
    "file host",
    "worker",
    "settings watch",
    "heartbeat",
    "job nudge",
    "session log",
    "database",
]


def _stopped(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The parts the lifespan stopped, in order."""
    messages = [r.getMessage() for r in caplog.records if r.name == boot.__name__]
    return [m.removeprefix("Stopped ") for m in messages if m.startswith("Stopped ")]


def _instance_ids() -> set[object]:
    with new_session() as db:
        return set(db.scalars(select(Instance.id)))


def test_a_normal_stop_ends_every_part_in_reverse_order(
    engine_db, caplog: pytest.LogCaptureFixture
) -> None:
    app = create_app(worker_factory=IdleWorker, require_local_token=False)

    with caplog.at_level(logging.DEBUG, logger=boot.__name__):
        with TestClient(app):
            assert _instance_ids() == {liveness.current_instance_id()}
            assert _stopped(caplog) == []

    assert _stopped(caplog) == LOCAL_STOP_ORDER
    assert _instance_ids() == set()


def test_a_start_that_fails_late_stops_every_started_part(
    engine_db, caplog: pytest.LogCaptureFixture
) -> None:
    """A taken file-host port, the last step, leaves nothing of the start behind."""
    finished: list[bool] = []

    class _RecordingWorker(IdleWorker):
        async def run(self) -> None:
            await super().run()
            finished.append(True)

    with socket.create_server(("127.0.0.1", 0)) as taken:
        # A set URL turns off the fallback to a free port.
        settings_override(
            mode="local",
            store={
                "file_host_port": taken.getsockname()[1],
                "file_host_url": "http://files.localhost",
            },
        )
        app = create_app(worker_factory=_RecordingWorker, require_local_token=False)
        with (
            caplog.at_level(logging.DEBUG, logger=boot.__name__),
            pytest.raises(OSError, match="in use"),
            TestClient(app),
        ):
            pass

    assert _stopped(caplog) == LOCAL_STOP_ORDER[1:]
    assert finished == [True]
    assert app.state.worker_task is None
    assert _instance_ids() == set()


def test_a_failing_stop_is_logged_and_the_later_stops_still_run(
    engine_db, caplog: pytest.LogCaptureFixture
) -> None:
    class _BrokenLog(MemorySessionLog):
        async def aclose(self) -> None:
            msg = "log broke"
            raise RuntimeError(msg)

    app = create_app(
        worker_factory=IdleWorker, serve_file_host=False, require_local_token=False
    )
    app.state.session_log = _BrokenLog()

    with caplog.at_level(logging.DEBUG, logger=boot.__name__), TestClient(app):
        pass

    (record,) = [
        r
        for r in caplog.records
        if r.name == boot.__name__ and "session log" in r.getMessage()
    ]
    assert record.levelno == logging.WARNING
    assert record.exc_info is not None
    assert "log broke" in str(record.exc_info[1])
    assert _stopped(caplog)[-2:] == ["job nudge", "database"]


def test_lifespan_marks_the_hub_dirs_before_any_sweep(engine_db) -> None:
    """An exec host sharing the volumes sees the marker from boot, not first sweep."""
    with TestClient(
        create_app(worker_factory=IdleWorker, require_local_token=False),
        base_url=LOCAL_BASE_URL,
    ):
        assert (projects_dir() / HUB_OWNED_MARKER).exists()
        assert (store_dir() / HUB_OWNED_MARKER).exists()


def test_the_server_app_starts_while_redis_does_not_answer(
    engine_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sign-ins need no Redis, so a login works during its outage."""
    monkeypatch.setattr(boot, "check_server_infrastructure", lambda _settings: None)
    # The rate limiter is off because it refuses to boot without its storage.
    settings_override(
        mode="server",
        infra={"redis_url": "redis://:pw@127.0.0.1:1/0", "ratelimit_enabled": False},
    )
    add_user(engine_db, username="alice", password=GOOD_PASSWORD)

    app = create_app(
        worker_factory=IdleWorker, serve_file_host=False, require_local_token=False
    )
    with TestClient(app, base_url="http://localhost:5173") as client:
        login = client.post(
            f"{API_V1_PREFIX}/auth/login",
            json={"identifier": "alice", "password": GOOD_PASSWORD},
        )
        me = client.get(f"{API_V1_PREFIX}/auth/me")

    assert login.status_code == 200
    assert me.status_code == 200


def test_lifespan_seeds_the_catalogue_from_an_env_connection(
    engine_db,
    fakellm_endpoint: FakeEndpoint,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An env-only connection is ready after boot, no admin visit to the models page."""
    monkeypatch.setattr(boot, "check_server_infrastructure", lambda _settings: None)
    fakellm_endpoint.models = [{"id": "gpt-4o"}]
    settings_override(
        mode="server",
        agent={"llm_api_key": "sk-test", "llm_base_url": fakellm_endpoint.url},
        infra={"ratelimit_enabled": False},
    )

    app = create_app(
        worker_factory=IdleWorker, serve_file_host=False, require_local_token=False
    )
    with TestClient(app) as client:
        with new_session() as db:
            authenticate_as(app, add_user(db))
        body = client.get(VERSION_PATH).json()

    assert body["agent"] == "ready"
    assert body["node_models"]["chat"] == "gpt-4o"
    assert fakellm_endpoint.calls["n"] == 1


def test_server_mode_api_import_leaves_agent_and_worker_loop_unloaded(
    tmp_path: Path,
) -> None:
    """A server api never runs the worker, so it never loads the agent or the loop.

    In a subprocess, since this test process imports the worker loop itself.
    """
    probe = (
        "import sys, pypsa_app.backend.main; "
        "loaded = [m for m in ('pypsa_app.backend.agent', 'pypsa_app.worker.loop') "
        "if m in sys.modules]; "
        "assert not loaded, loaded"
    )
    env = os.environ | {
        "PYPSA_APP_MODE": "server",
        **BUCKET_ENV,
        "PYPSA_APP_INFRA_DATABASE_URL": POSTGRES_URL,
        "PYPSA_APP_INFRA_REDIS_URL": REDIS_URL,
    }

    result = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr


def test_local_lifespan_builds_a_fresh_worker_per_entry(engine_db) -> None:
    app = create_app(worker_factory=IdleWorker, require_local_token=False)

    with TestClient(app):
        first = app.state.worker
    with TestClient(app):
        second = app.state.worker
        assert second is not first
        assert not second._stopping.is_set()


def test_a_crashed_worker_loop_is_logged_and_unhealthy(
    engine_db, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class _CrashingWorker(Worker):
        async def run(self) -> None:
            msg = "loop broke"
            raise RuntimeError(msg)

    app = create_app(worker_factory=_CrashingWorker, require_local_token=False)

    with (
        caplog.at_level(logging.ERROR, logger=boot.__name__),
        TestClient(app, base_url=LOCAL_BASE_URL) as client,
    ):
        wait_for(
            lambda: True if app.state.worker_task.done() else None,
            timeout=10,
            interval=0.01,
            message="the crashing worker never ended",
        )
        check = client.get("/health").json()["checks"]["worker"]

    assert check == {"status": "unhealthy", "detail": "worker loop crashed"}
    record = next(r for r in caplog.records if r.name == boot.__name__)
    assert record.exc_info is not None
    assert "loop broke" in str(record.exc_info[1])


def test_the_agent_api_carries_only_the_session_and_graph_routes() -> None:
    spec = json.loads((Path(__file__).parents[2] / "openapi.json").read_text())

    agent_paths = [p for p in spec["paths"] if p.startswith(f"{API_V1_PREFIX}/agent/")]

    assert agent_paths
    sessions, graph = f"{API_V1_PREFIX}/agent/sessions", f"{API_V1_PREFIX}/agent/graph"
    assert all(p.startswith(sessions) or p == graph for p in agent_paths)


def test_the_map_values_route_references_step_and_target_components() -> None:
    spec = json.loads((Path(__file__).parents[2] / "openapi.json").read_text())

    assert {"Step", "MapTarget"} <= set(spec["components"]["schemas"])
    params = spec["paths"][
        f"{API_V1_PREFIX}/projects/{{project_id}}/networks/map/values"
    ]["get"]["parameters"]
    by_name = {p["name"]: p["schema"] for p in params}
    assert by_name["target"] == {"$ref": "#/components/schemas/MapTarget"}
    assert {"$ref": "#/components/schemas/Step"} in by_name["step"]["anyOf"]


class _DatabasePreparedError(Exception):
    pass


@pytest.fixture
def boot_stops_at_the_database(monkeypatch: pytest.MonkeyPatch) -> None:
    def _prepare() -> None:
        raise _DatabasePreparedError

    monkeypatch.setattr(boot, "_prepare_database", _prepare)


@pytest.mark.usefixtures("boot_stops_at_the_database")
def test_lifespan_checks_server_infrastructure_before_preparing_the_database(
    engine_db,
) -> None:
    settings_override(mode="server", infra={"ratelimit_enabled": False})

    with (
        pytest.raises(RuntimeError, match="postgresql"),
        TestClient(create_app(worker_factory=IdleWorker, require_local_token=False)),
    ):
        pass


@pytest.mark.usefixtures("boot_stops_at_the_database")
def test_the_lifespan_logs_the_database_url_without_its_password(
    engine_db, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(boot, "check_server_infrastructure", lambda _settings: None)
    settings_override(
        mode="server",
        infra={
            "database_url": "postgresql://u:Qz1/Qz2?Qz3#Qz4@h:5432/db",
            "ratelimit_enabled": False,
        },
    )

    with (
        caplog.at_level(logging.INFO, logger=boot.__name__),
        pytest.raises(_DatabasePreparedError),
        TestClient(create_app(worker_factory=IdleWorker, require_local_token=False)),
    ):
        pass

    assert "postgresql://u:***@h:5432/db" in caplog.text
    assert "Qz" not in caplog.text


def test_the_lifespan_builds_its_worker_through_the_app_worker_factory(
    engine_db,
) -> None:
    built: list[dict[str, object]] = []

    def factory(**kwargs: object) -> IdleWorker:
        built.append(kwargs)
        return IdleWorker(**kwargs)

    app = create_app(worker_factory=factory, require_local_token=False)

    assert app.state.worker_factory is factory
    with TestClient(app):
        assert isinstance(app.state.worker, IdleWorker)
    assert len(built) == 1


def _runs_reported(app: FastAPI) -> bool:
    return TestClient(app).get(VERSION_PATH).json()["runs_enabled"]


def test_runs_stay_off_when_a_backends_file_appears_and_settings_reload(
    db, tmp_path: Path
) -> None:
    app = build_authenticated(app={"data_dir": str(tmp_path)})
    (tmp_path / "backends.yaml").write_text(ONE_BACKEND)

    runtime_settings.reload(db)

    assert _runs_reported(app) is False


def test_runs_stay_off_after_a_live_backends_file_write(db, tmp_path: Path) -> None:
    app = build_authenticated(app={"data_dir": str(tmp_path)})
    backends = tmp_path / "elsewhere.yaml"
    backends.write_text(ONE_BACKEND)

    runtime_settings.write(db, {"runs.backends_file": str(backends)}, actor="admin")

    assert _runs_reported(app) is False


def test_runs_stay_on_when_the_backends_file_goes_and_settings_reload(
    db, tmp_path: Path
) -> None:
    backends = tmp_path / "backends.yaml"
    backends.write_text(ONE_BACKEND)
    app = build_authenticated(app={"data_dir": str(tmp_path)})
    backends.unlink()

    runtime_settings.reload(db)

    assert _runs_reported(app) is True


@pytest.mark.parametrize(
    ("mode", "runtime", "warnings"),
    [
        ("server", "unsafe-process", 1),
        ("server", "microvm", 0),
        ("server", "disabled", 0),
        # Local mode pins unsafe-process itself.
        ("local", None, 0),
    ],
)
def test_the_lifespan_warns_once_that_a_server_runs_code_unconfined(
    engine_db,
    caplog: pytest.LogCaptureFixture,
    mode: str,
    runtime: str | None,
    warnings: int,
) -> None:
    if runtime is not None:
        settings_override(
            mode=mode,
            runs={**EXEC_HOST_SETTINGS["runs"], "exec_runtime": runtime},
            infra={"ratelimit_enabled": False},
        )
    # The server rows stop at the infrastructure check: the database here is sqlite.
    boots = (
        pytest.raises(RuntimeError, match="postgresql")
        if mode == "server"
        else nullcontext()
    )

    with (
        caplog.at_level(logging.WARNING, logger=infrastructure.__name__),
        boots,
        TestClient(create_app(worker_factory=IdleWorker, require_local_token=False)),
    ):
        pass

    said = [r for r in caplog.records if "without isolation" in r.getMessage()]
    assert len(said) == warnings
    assert all(r.levelno == logging.WARNING for r in said)
