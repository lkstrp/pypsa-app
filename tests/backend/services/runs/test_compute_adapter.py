"""Unit tests for `ComputeAdapter`: lazy start, config mapping, error mapping.

`test_compute_contract.py` already exercises `ComputeAdapter` end to end
through a real `ProcessTransport`. These tests instead use a fake transport to
pin down behavior a contract test cannot see directly: how many times the
underlying shell's `start()` runs, and the exact mapping from `Settings` to
`RunnerConfig`.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import pytest

from pypsa_app.backend.errors import (
    NotFoundError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.models import ComputeBackendRow
from pypsa_app.backend.services.runs.compute import (
    BackendBusyError,
    ExecHostMissingError,
    ProposalState,
    adapter,
)
from pypsa_app.backend.services.runs.compute.adapter import (
    ComputeAdapter,
)
from pypsa_app.backend.services.runs.compute.mirror import HubMirror
from pypsa_app.backend.services.runs.compute.resolve import resolve_backend
from pypsa_app.backend.workdir.paths import store_dir
from runner._backend import ShellBackend
from runner._config import DEFAULT_SNAKEMAKE_ARGS, RunnerConfig
from runner._errors import (
    EnvBusyError,
    EnvInstallError,
    NoLockfileError,
    RunnerBusyError,
    TransportError,
    VmHostError,
    VmImageError,
)
from runner._models import JobCreate
from runner._transport import CommandResult
from runner._transports.slurm_ssh import ProfileError
from runner.exechost._wire import ErrorBody
from runner.exechost.client import ExecHostClient
from tests.support.fakes.transport import FakeTransport
from tests.support.settings import settings_override

if TYPE_CHECKING:
    from collections.abc import Callable

WORKDIR = "/work/project"
JOB_ID = "job-1"

POSTGRES_URL = "postgresql+psycopg2://u:p@localhost:5432/db"
REDIS_URL = "redis://localhost:6379/0"


def _live_transport() -> FakeTransport:
    """A fake whose spawned run is live at once, over a clean git checkout."""
    transport = FakeTransport(live_on_spawn=True)
    transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
    transport.responses["status --porcelain"] = CommandResult(0, "", "")
    return transport


class _FlakyStartTransport(FakeTransport):
    """The first `start()` fails the way an unreachable host does."""

    def __init__(self) -> None:
        super().__init__(live_on_spawn=True)

    async def start(self) -> None:
        await super().start()
        if self.start_calls == 1:
            msg = "host unreachable"
            raise TransportError(msg)


class _AlwaysBusyTransport(FakeTransport):
    """Every launch attempt reports every run VM slot already held."""

    async def spawn_detached(
        self,
        script: str,
        *,
        job_id: str,
        workdir: str,
        max_duration: float | None = None,
    ) -> None:
        raise RunnerBusyError


class _HostBrokenTransport(FakeTransport):
    """The host itself refuses the microvm runtime (no `/dev/kvm`, say)."""

    async def start(self) -> None:
        raise VmHostError("no /dev/kvm on this host")


class _ImageBrokenTransport(FakeTransport):
    """The configured guest image will not load or boot."""

    async def start(self) -> None:
        raise VmImageError("guest image failed to boot-probe")


def _backend(
    transport: FakeTransport, local_runtime: str = "unsafe-process"
) -> ComputeAdapter:
    config = RunnerConfig(local_runtime=local_runtime)
    return ComputeAdapter(ShellBackend(transport, config))


async def test_first_create_starts_shell_once_later_calls_never_restart() -> None:
    transport = _live_transport()
    backend = _backend(transport)

    await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))
    assert transport.start_calls == 1

    await backend.status(JOB_ID, WORKDIR)
    await backend.tail(JOB_ID, WORKDIR, "console", 0)
    await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))  # idempotent create

    assert transport.start_calls == 1


async def test_first_status_starts_shell_once() -> None:
    transport = _live_transport()
    backend = _backend(transport)

    with pytest.raises(NotFoundError):
        await backend.status(JOB_ID, WORKDIR)
    with pytest.raises(NotFoundError):
        await backend.status(JOB_ID, WORKDIR)

    assert transport.start_calls == 1


async def test_concurrent_first_calls_start_the_shell_once() -> None:
    transport = _live_transport()
    backend = _backend(transport)

    results = await asyncio.gather(
        *[backend.status(JOB_ID, WORKDIR) for _ in range(5)],
        return_exceptions=True,
    )

    assert all(isinstance(r, NotFoundError) for r in results)
    assert transport.start_calls == 1


@pytest.mark.parametrize(
    ("make_transport", "error"),
    [(_FlakyStartTransport, UnavailableError), (_live_transport, NotFoundError)],
    ids=["failed-start", "after-a-verb"],
)
async def test_stop_after_a_verb_stops_the_shell_once(
    make_transport: type[FakeTransport], error: type[Exception]
) -> None:
    transport = make_transport()
    backend = _backend(transport)
    with pytest.raises(error):
        await backend.status(JOB_ID, WORKDIR)

    await backend.stop()

    assert transport.stop_calls == 1


async def test_stop_during_an_in_flight_start_leaves_the_shell_stopped() -> None:
    gate = asyncio.Event()

    class _SlowStart(FakeTransport):
        async def start(self) -> None:
            await gate.wait()
            await super().start()

    transport = _SlowStart()
    backend = _backend(transport)
    call = asyncio.ensure_future(backend.status(JOB_ID, WORKDIR))
    await asyncio.sleep(0)

    await backend.stop()
    gate.set()
    await asyncio.gather(call, return_exceptions=True)

    assert transport.stop_calls == 1
    assert transport.start_calls == 0


async def test_a_failed_start_is_retried_by_the_next_call() -> None:
    transport = _FlakyStartTransport()
    backend = _backend(transport)

    with pytest.raises(UnavailableError):
        await backend.status(JOB_ID, WORKDIR)
    with pytest.raises(NotFoundError):
        await backend.status(JOB_ID, WORKDIR)

    assert transport.start_calls == 2


def test_resolve_backend_refuses_an_inactive_local_row() -> None:
    row = ComputeBackendRow(name="local", type="local", is_active=False)

    with pytest.raises(UnavailableError) as exc:
        resolve_backend(row)

    assert exc.value.status_code == 503
    assert exc.value.detail == "backend local is inactive"


def test_from_settings_maps_the_local_fields() -> None:
    settings_override(runs={"pixi_path": "/usr/bin/pixi"})

    config = ComputeAdapter.from_settings(local_runtime="unsafe-process")._shell._config

    assert config.local_runtime == "unsafe-process"
    assert config.pixi_path == "/usr/bin/pixi"
    assert not hasattr(config, "vm")
    assert config.site_tier == str(store_dir() / "tier")
    assert config.default_snakemake_args == DEFAULT_SNAKEMAKE_ARGS


def test_from_settings_builds_in_process_without_an_exec_host_url() -> None:
    backend = ComputeAdapter.from_settings(local_runtime="unsafe-process")

    assert isinstance(backend._shell, ShellBackend)


def test_from_settings_refuses_to_run_in_process_in_server_mode() -> None:
    settings_override(
        mode="server",
        infra={"database_url": POSTGRES_URL, "redis_url": REDIS_URL},
    )

    with pytest.raises(ExecHostMissingError) as exc:
        ComputeAdapter.from_settings(local_runtime="unsafe-process")

    assert "PYPSA_APP_RUNS_EXEC_HOST_URL" in exc.value.detail


def test_from_settings_picks_the_client_when_the_exec_host_url_is_set() -> None:
    settings_override(
        mode="server",
        infra={"database_url": POSTGRES_URL, "redis_url": REDIS_URL},
        runs={
            "exec_runtime": "unsafe-process",
            "exec_host_url": "http://exec-host:8000",
            "exec_host_secret": "s" * 16,
        },
    )
    backend = ComputeAdapter.from_settings(local_runtime="unsafe-process")

    assert isinstance(backend._shell, ExecHostClient)


def test_from_settings_hands_the_client_the_configured_runtime() -> None:
    settings_override(
        mode="server",
        infra={"database_url": POSTGRES_URL, "redis_url": REDIS_URL},
        runs={
            "exec_runtime": "microvm",
            "exec_host_url": "http://exec-host:8000",
            "exec_host_secret": "s" * 16,
        },
    )

    backend = ComputeAdapter.from_settings(local_runtime="unsafe-process")

    assert isinstance(backend._shell, ExecHostClient)
    assert backend._shell._expected_runtime == "microvm"


async def test_a_host_reporting_a_weaker_runtime_gets_no_work() -> None:
    seen: list[str] = []
    health = {"status": "ok", "transport": True, "runtime": "unsafe-process"}

    def _host(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.method} {request.url.path}")
        if request.url.path == "/health":
            return httpx.Response(200, json=health)
        return httpx.Response(200, json={})

    client = ExecHostClient(
        "http://exec-host:8000",
        "s" * 16,
        transport=httpx.MockTransport(_host),
        expected_runtime="microvm",
    )
    backend = ComputeAdapter(client)

    try:
        with pytest.raises(UnavailableError, match="unsafe-process"):
            await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))
    finally:
        await backend.stop()
    assert set(seen) == {"GET /health"}


async def test_health_reports_a_runtime_mismatch_as_degraded_with_transport_up() -> (
    None
):
    def _host(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"status": "ok", "transport": True, "runtime": "unsafe-process"}
        )

    client = ExecHostClient(
        "http://exec-host:8000",
        "s" * 16,
        transport=httpx.MockTransport(_host),
        expected_runtime="microvm",
    )
    backend = ComputeAdapter(client)

    try:
        health = await backend.health()
    finally:
        await backend.stop()

    assert health.status == "degraded"
    assert health.transport is True
    assert health.detail
    assert "microvm" in health.detail


async def test_client_raised_runner_busy_error_surfaces_as_a_503_compute_error() -> (
    None
):
    """A full exec host answers 503 `RunnerBusyError`, giving `BackendBusyError`."""

    def _busy(_request: httpx.Request) -> httpx.Response:
        body = ErrorBody(error="RunnerBusyError", detail="no free slot")
        return httpx.Response(503, content=body.model_dump_json())

    client = ExecHostClient(
        "http://exec-host:8000",
        "s" * 16,
        transport=httpx.MockTransport(_busy),
    )
    backend = ComputeAdapter(client)
    backend._started = True  # skip the /health probe

    with pytest.raises(BackendBusyError) as exc:
        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

    assert exc.value.detail


async def test_path_outside_root_surfaces_as_unavailable() -> None:
    def _refused(_request: httpx.Request) -> httpx.Response:
        body = ErrorBody(error="PathOutsideRootError", detail="outside the root")
        return httpx.Response(403, content=body.model_dump_json())

    client = ExecHostClient(
        "http://exec-host:8000", "s" * 16, transport=httpx.MockTransport(_refused)
    )
    backend = ComputeAdapter(client)
    backend._started = True

    with pytest.raises(UnavailableError):
        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))


async def test_unreachable_exec_host_surfaces_as_a_503_and_health_as_degraded() -> None:
    def _down(_request: httpx.Request) -> httpx.Response:
        msg = "refused"
        raise httpx.ConnectError(msg)

    client = ExecHostClient(
        "http://exec-host:8000", "s" * 16, transport=httpx.MockTransport(_down)
    )
    backend = ComputeAdapter(client)

    with pytest.raises(UnavailableError) as exc:
        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

    assert not isinstance(exc.value, BackendBusyError)
    health = await backend.health()
    assert health.status == "degraded"
    assert health.transport is False
    assert health.detail


async def test_runner_busy_error_surfaces_as_backend_busy() -> None:
    transport = _AlwaysBusyTransport()
    transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
    transport.responses["status --porcelain"] = CommandResult(0, "", "")
    backend = _backend(transport)

    with pytest.raises(BackendBusyError) as exc:
        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

    assert exc.value.detail


async def test_profile_error_surfaces_as_unprocessable_with_its_prose() -> None:
    class _NoProfile(FakeTransport):
        async def probe(self) -> str | None:
            return None

    backend = _backend(_NoProfile())

    async def _raise(workdir: str) -> None:
        raise ProfileError("profile 'x' not found")

    backend._shell.ensure_env = _raise

    with pytest.raises(UnprocessableError) as exc:
        await backend.ensure_env(WORKDIR)

    assert exc.value.detail == "profile 'x' not found"


@pytest.mark.parametrize(
    "error",
    [
        EnvInstallError("pixi install --locked failed (exit 1)"),
        NoLockfileError("the workflow has no pixi.lock"),
    ],
    ids=["install", "no-lockfile"],
)
async def test_env_failures_surface_as_unprocessable_with_their_detail(
    error: Exception,
) -> None:
    """The run's reason carries the text and `launch` does not retry it."""

    class _Idle(FakeTransport):
        async def probe(self) -> str | None:
            return None

    backend = _backend(_Idle())
    calls = 0

    async def _raise(workdir: str) -> None:
        nonlocal calls
        calls += 1
        raise error

    backend._shell.ensure_env = _raise

    with pytest.raises(UnprocessableError) as created:
        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))
    with pytest.raises(UnprocessableError) as ensured:
        await backend.ensure_env(WORKDIR)

    assert created.value.detail == str(error)
    assert ensured.value.detail == str(error)
    assert calls == 2


async def test_env_busy_surfaces_as_unavailable_so_launch_retries() -> None:
    class _Idle(FakeTransport):
        async def probe(self) -> str | None:
            return None

    backend = _backend(_Idle())

    async def _raise(workdir: str) -> None:
        msg = "another install of this environment did not finish in time"
        raise EnvBusyError(msg)

    backend._shell.ensure_env = _raise

    with pytest.raises(UnavailableError):
        await backend.ensure_env(WORKDIR)


async def test_local_runs_disabled_error_surfaces_as_unavailable() -> None:
    backend = _backend(FakeTransport(), local_runtime="disabled")

    with pytest.raises(UnavailableError):
        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))


@pytest.mark.parametrize(
    ("transport_cls", "detail"),
    [
        (_HostBrokenTransport, "the worker host cannot run microVMs"),
        (_ImageBrokenTransport, "the run VM guest image failed to load"),
    ],
    ids=["vm-host", "vm-image"],
)
async def test_a_vm_start_error_surfaces_as_a_fixed_unavailable(
    transport_cls: type[FakeTransport], detail: str
) -> None:
    """The host's preflight failure (no `/dev/kvm`, say) and a guest image
    that fails to load keep their own fixed details, never anything
    client-facing."""
    backend = _backend(transport_cls())

    with pytest.raises(UnavailableError) as exc:
        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

    assert exc.value.detail == detail


async def test_read_workdir_tail_surfaces_a_permission_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = _backend(_live_transport())
    (tmp_path / "a.log").write_text("x")

    def _denied(self: Path, *args: object, **kwargs: object) -> None:
        raise PermissionError

    monkeypatch.setattr(Path, "open", _denied)

    with pytest.raises(PermissionError):
        await backend.read_workdir_tail(str(tmp_path), "a.log", 10)


async def test_deliver_proposal_asks_the_mirror_and_a_hub_run_has_none() -> None:
    class _Mirror(HubMirror):
        async def deliver_proposal(self, job_id: str, workdir: str) -> ProposalState:
            return "pending" if (job_id, workdir) == (JOB_ID, WORKDIR) else "none"

    shell = ShellBackend(
        _live_transport(), RunnerConfig(local_runtime="unsafe-process")
    )
    backend = ComputeAdapter(shell, mirror=_Mirror())
    backend._started = True
    assert await backend.deliver_proposal(JOB_ID, WORKDIR) == "pending"
    assert await backend.deliver_proposal("other", WORKDIR) == "none"

    hub = ComputeAdapter(shell)
    hub._started = True
    assert await hub.deliver_proposal(JOB_ID, WORKDIR) == "none"


async def test_a_runtime_mismatch_still_lets_a_fresh_adapter_cancel() -> None:
    seen: list[str] = []
    health = {"status": "ok", "transport": True, "runtime": "unsafe-process"}

    def _host(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.method} {request.url.path}")
        if request.url.path == "/health":
            return httpx.Response(200, json=health)
        return httpx.Response(
            200,
            json={
                "job_id": JOB_ID,
                "state": "exited",
                "reason": "cancelled",
                "workdir": WORKDIR,
            },
        )

    client = ExecHostClient(
        "http://exec-host:8000",
        "s" * 16,
        transport=httpx.MockTransport(_host),
        expected_runtime="microvm",
    )
    backend = ComputeAdapter(client)

    try:
        status = await backend.cancel(JOB_ID, WORKDIR)
    finally:
        await backend.stop()
    assert f"POST /jobs/{JOB_ID}/cancel" in seen
    assert status.job_id == JOB_ID
    assert status.state == "exited"
    assert status.reason == "cancelled"


@pytest.mark.parametrize(
    ("extra", "check"),
    [
        ({"held": ["d/empty"]}, lambda body: body.held == ["d/empty"]),
        (
            {
                "files": [{"path": "actual.nc", "hash": "a" * 64, "size": 1}],
                "entries": [
                    {
                        "path": "results/networks/solved.nc",
                        "kind": "link",
                        "target": "../../actual.nc",
                    }
                ],
            },
            lambda body: (
                [(e.path, e.target) for e in body.entries]
                == [("results/networks/solved.nc", "../../actual.nc")]
            ),
        ),
    ],
    ids=["held-paths", "link-entries"],
)
def test_a_pulled_proposal_carries_its_held_paths_and_link_entries(
    extra: dict[str, object], check: Callable[[object], bool]
) -> None:
    document = {
        "base_version": 1,
        "bundle_hash": None,
        "refs_digest": None,
        "origin_url": None,
        "pinned_ref": None,
        "run_id": "00000000-0000-0000-0000-000000000001",
        "project_id": "00000000-0000-0000-0000-000000000002",
        "files": [],
        **extra,
    }

    assert check(adapter._pulled_body(document))
