"""The hub's site sweep phase: demotes tier objects, never drops a workdir."""

from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Literal

import pytest
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import select

from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    ComputeBackendRow,
    LedgerEntry,
    MessageStatus,
    Meter,
    Project,
    Run,
    RunStatus,
    SnapshotCause,
    StoreGcState,
    StorePublishRequest,
    User,
)
from pypsa_app.backend.services.metering.compute import record_run_samples
from pypsa_app.backend.services.projects import publish as hub
from pypsa_app.backend.services.runs.compute.kinds.base import (
    BackendKind,
    Caps,
    MeterSpec,
    UsageSource,
)
from pypsa_app.backend.services.runs.compute.kinds.local import LocalKind
from pypsa_app.backend.services.runs.compute.kinds.registry import kinds
from pypsa_app.backend.services.runs.compute.kinds.slurm_ssh import SlurmSshKind
from pypsa_app.backend.services.runs.compute.resolve import resolve_backend
from pypsa_app.backend.workdir.paths import (
    pixi_store_dir,
    project_dir,
    projects_dir,
    store_dir,
)
from pypsa_app.backend.workdir.tree import open_workdir_file
from pypsa_app.worker import site_sweep
from runner._errors import TransportError
from runner._models import UsageSample
from runner._sitesweep import DAY_S
from runner._transports.site_sweep import SweepReport
from runner.contentstore import DirectoryStore
from runner.pixi import ENV_READY_FILE, PixiLayout, lock_hash
from runner.plugin.pypsa_app_snapshot._uses import touch_use
from runner.sitetier import tier_root
from tests.support.fakes.compute import FakeComputeBackend
from tests.support.hubstore import hub_bucket
from tests.support.settings import settings_override
from tests.support.workdir import add_live_run, link_cached_output

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session


@pytest.fixture
def world(
    store_env, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Session, Project]]:
    db, _user, project = store_env
    for _ in hub_bucket(monkeypatch):
        yield db, project


@pytest.fixture
def hub_world(world) -> tuple[Session, Project]:
    """A hub with a one-day idle limit, which `_hub_sweep` runs two days past."""
    settings_override(
        mode="server", store={"sweep_interval_seconds": 0, "site_idle_days": 1}
    )
    return world


def _hub_sweep(**kwargs) -> site_sweep.SiteSweepResult:
    """One site sweep two days ahead, so a one-day idle limit has passed."""
    return site_sweep.site_sweep(now=time.time() + 2 * DAY_S, **kwargs)


def test_an_idle_days_of_zero_is_refused() -> None:
    with pytest.raises(ValidationError):
        settings_override(store={"site_idle_days": 0})


def _tier() -> Path:
    return Path(tier_root(str(store_dir())))


def _linked(project: Project, rel: str, data: bytes) -> str:
    """A tier object linked from the project's workdir, also held in the bucket."""
    digest = hashlib.sha256(data).hexdigest()
    src = project_dir(project) / ".stage"
    src.write_bytes(data)
    DirectoryStore(_tier()).put(src, move=True)
    link_cached_output(project, rel, _object(digest))
    return digest


def _object(digest: str) -> Path:
    return _tier() / "objects" / digest[:2] / digest


def test_an_idle_object_is_demoted_and_its_link_fetches_again(hub_world) -> None:
    _db, project = hub_world
    data = b"netcdf" * 50
    digest = _linked(project, "results/net.nc", data)
    hub.bucket().put_bytes(f"objects/{digest}", data)

    result = _hub_sweep()

    assert result.ran is True
    assert not _object(digest).exists()
    link = project_dir(project) / "results/net.nc"
    assert link.is_symlink()
    assert not link.exists()
    assert project_dir(project).is_dir()
    with open_workdir_file(project, "results/net.nc") as f:
        assert f.read() == data
    assert _object(digest).exists()


def test_the_hub_marks_its_shared_dirs(hub_world) -> None:
    from runner._sitesweep import HUB_OWNED_MARKER

    _hub_sweep()

    assert (projects_dir() / HUB_OWNED_MARKER).exists()
    assert (store_dir() / HUB_OWNED_MARKER).exists()


def test_a_live_runs_links_survive(hub_world) -> None:
    db, project = hub_world
    digest = _linked(project, "results/net.nc", b"live")
    add_live_run(db, project, RunStatus.RUNNING)

    _hub_sweep()

    assert _object(digest).exists()


def test_a_live_agent_turn_keeps_its_links(hub_world) -> None:
    db, project = hub_world
    digest = _linked(project, "a.nc", b"turn")
    user = db.scalars(select(User)).one()
    session = AgentSession(project_id=project.id, user_id=user.id)
    db.add(session)
    db.flush()
    db.add(
        AgentMessage(
            session_id=session.id,
            role="assistant",
            parts={"version": 1, "parts": []},
            status=MessageStatus.STREAMING,
        )
    )
    db.commit()

    _hub_sweep()

    assert _object(digest).exists()


def test_a_settled_run_does_not_protect(hub_world) -> None:
    db, project = hub_world
    digest = _linked(project, "a.nc", b"done")
    add_live_run(db, project, RunStatus.COMPLETED)

    _hub_sweep()

    assert not _object(digest).exists()


def test_a_settled_but_unpublished_runs_links_survive(hub_world) -> None:
    db, project = hub_world
    digest = _linked(project, "results/out.nc", b"only local copy")
    db.add(
        Run(
            id=uuid.uuid4(),
            project_id=project.id,
            workflow="wf",
            status=RunStatus.COMPLETED,
            published=False,
        )
    )
    db.commit()

    _hub_sweep()

    assert _object(digest).exists()


def test_a_pending_publish_request_keeps_its_projects_links(hub_world) -> None:
    db, project = hub_world
    digest = _linked(project, "results/out.nc", b"not yet snapshotted")
    db.add(StorePublishRequest(project_id=project.id, cause=SnapshotCause.WRITE))
    db.commit()

    _hub_sweep()

    assert _object(digest).exists()


def test_an_undelivered_proposal_blob_is_kept(hub_world) -> None:
    _db, project = hub_world
    named = hashlib.sha256(b"proposed").hexdigest()
    src = project_dir(project) / ".stage"
    src.write_bytes(b"proposed")
    DirectoryStore(_tier()).put(src, move=True)
    ctl = project_dir(project) / ".pypsa-app/runs/r1"
    ctl.mkdir(parents=True)
    (ctl / "proposal.json").write_text(json.dumps({"files": [{"hash": named}]}))

    _hub_sweep()

    assert _object(named).exists()


def test_an_unreadable_proposal_skips_the_object_sweep(hub_world) -> None:
    _db, project = hub_world
    digest = _linked(project, "a.nc", b"x")
    ctl = project_dir(project) / ".pypsa-app/runs/r1"
    ctl.mkdir(parents=True)
    (ctl / "proposal.json").write_text("{not json")

    _hub_sweep()

    assert _object(digest).exists()


def test_a_run_admitted_after_the_plan_keeps_its_links(hub_world, monkeypatch) -> None:
    db, project = hub_world
    # A tier over its cap, so the least recently used object goes.
    settings_override(store={"site_cap_bytes": 0})
    digest = _linked(project, "results/net.nc", b"input")
    now = time.time() + 2 * DAY_S
    real_plan = site_sweep.plan_sweep

    def plan_then_admit():
        plan = real_plan()
        # A run is admitted and its workdir restored before `sweep()` reads its clock.
        add_live_run(db, project, RunStatus.RUNNING)
        touch_use(_tier(), digest, now=now - 1)
        return plan

    monkeypatch.setattr(site_sweep, "plan_sweep", plan_then_admit)

    site_sweep.site_sweep(now=now)

    assert _object(digest).exists(), "a live run's linked blob was evicted"
    assert (project_dir(project) / "results/net.nc").exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a 000 directory")
def test_an_unreadable_subdirectory_skips_the_object_sweep(hub_world) -> None:
    db, project = hub_world
    digest = _linked(project, "resources/input.nc", b"x")
    add_live_run(db, project, RunStatus.RUNNING)
    hidden = project_dir(project) / "resources"
    hidden.chmod(0)
    try:
        _hub_sweep()
    finally:
        hidden.chmod(0o755)

    assert _object(digest).exists()


def _env(digest: str) -> Path:
    env = Path(PixiLayout.from_root(str(pixi_store_dir())).envs_dir) / digest
    env.mkdir(parents=True)
    ready = env / ENV_READY_FILE
    ready.write_text("")
    old = time.time() - 30 * 86400
    os.utime(ready, (old, old))
    return env


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_local_mode_keeps_objects_but_prunes_envs(world) -> None:
    _db, project = world
    digest = _linked(project, "a.nc", b"local")
    stale = _env("e" * 64)

    site_sweep.site_sweep()

    assert _object(digest).exists()
    assert not stale.exists()


def test_an_env_named_by_a_workdir_lock_survives(hub_world) -> None:
    _db, _project = hub_world
    workdir = project_dir(_project)
    workdir.mkdir(parents=True, exist_ok=True)
    (workdir / "pixi.lock").write_text("version: 6\n")
    kept = lock_hash(workdir)
    assert kept
    env = _env(kept)
    other = _env("b" * 64)

    _hub_sweep()

    assert env.exists()
    assert not other.exists()


def test_the_phase_is_paced_and_stamps_after_a_failure(hub_world, monkeypatch) -> None:
    db, _project = hub_world
    settings_override(store={"sweep_interval_seconds": 3600})
    assert _hub_sweep().ran is True
    assert _hub_sweep().ran is False

    db.query(StoreGcState).filter_by(id=2).delete()
    db.commit()

    def fail(*_args, **_kwargs):
        raise RuntimeError

    monkeypatch.setattr(site_sweep, "_sweep_tier", fail)
    with pytest.raises(RuntimeError):
        _hub_sweep()
    assert _hub_sweep().ran is False
    assert os is not None


class _FakeTransport:
    """Records what the sweep hands the login node, mirrors named after the workdir."""

    calls: ClassVar[list[dict]] = []
    fail = False

    async def mirror(self, workdir: str) -> str:
        return f"/remote/{Path(workdir).name}"

    async def sweep(self, protect_mirrors, keep_envs, budget, **limits):
        if _FakeTransport.fail:
            msg = "ssh is down"
            raise TransportError(msg)
        _FakeTransport.calls.append(
            {"mirrors": sorted(protect_mirrors), "envs": keep_envs, **limits}
        )
        return SweepReport(objects=1)


@pytest.fixture
def z3(hub_world, tmp_path: Path):
    db, project = hub_world
    backends = tmp_path / "backends.yaml"
    backends.write_text(
        "backends:\n"
        "  - {name: z3, type: slurm-ssh, host: z3, cache_cap_mib: 2, idle_days: 5}\n"
        "  - {name: other, type: slurm-ssh, host: other}\n"
    )
    settings_override(runs={"backends_file": str(backends)})
    rows = {
        name: ComputeBackendRow(name=name, type="slurm-ssh", is_active=True)
        for name in ("z3", "other")
    }
    db.add_all(rows.values())
    db.commit()
    _FakeTransport.calls = []
    _FakeTransport.fail = False
    kinds.install(
        {
            kind.name: kind
            for kind in (
                LocalKind(),
                SlurmSshKind(transport_for=lambda _: _FakeTransport()),
            )
        }
    )
    return db, project, rows


def test_each_backend_gets_its_live_mirrors_env_keep_set_and_limits(z3) -> None:
    db, project, rows = z3
    settled = Project(name="settled")
    unpublished = Project(name="unpublished")
    elsewhere = Project(name="elsewhere")
    db.add_all([settled, unpublished, elsewhere])
    db.flush()
    for p in (settled, unpublished, elsewhere):
        project_dir(p).mkdir(parents=True, exist_ok=True)
    add_live_run(db, project, RunStatus.RUNNING, backend=rows["z3"])
    add_live_run(
        db, unpublished, RunStatus.COMPLETED, backend=rows["z3"], published=False
    )
    add_live_run(db, settled, RunStatus.COMPLETED, backend=rows["z3"], published=True)
    add_live_run(db, elsewhere, RunStatus.RUNNING, backend=rows["other"])
    (project_dir(project) / "pixi.toml").write_text("[project]\nname='x'\n")
    (project_dir(project) / "pixi.lock").write_text("version: 6\n")
    keep = lock_hash(project_dir(project))

    result = _hub_sweep()

    by_cap = {c["cap_bytes"]: c for c in _FakeTransport.calls}
    z3_call = by_cap[2 * 1024 * 1024]
    assert z3_call["mirrors"] == sorted(
        f"/remote/{project_dir(p).name}" for p in (project, unpublished, elsewhere)
    )
    assert keep in z3_call["envs"]
    assert z3_call["idle_days"] == 5
    assert by_cap[None]["mirrors"] == z3_call["mirrors"]
    assert by_cap[None]["idle_days"] == 14
    assert result.z3_deleted == 2


def test_a_backend_protects_the_live_workdirs_of_every_backend(z3) -> None:
    db, project, rows = z3
    elsewhere = Project(name="elsewhere")
    db.add(elsewhere)
    db.flush()
    project_dir(elsewhere).mkdir(parents=True, exist_ok=True)
    add_live_run(db, project, RunStatus.RUNNING, backend=rows["z3"])
    add_live_run(db, elsewhere, RunStatus.RUNNING, backend=rows["other"])

    _hub_sweep()

    everything = sorted(f"/remote/{project_dir(p).name}" for p in (project, elsewhere))
    assert [c["mirrors"] for c in _FakeTransport.calls] == [everything, everything]


def test_the_clock_is_read_before_the_live_workdirs(
    z3, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project, rows = z3
    add_live_run(db, project, RunStatus.RUNNING, backend=rows["z3"])
    events: list[str] = []
    real = site_sweep._live_workdirs

    def live(backend_id):
        events.append("live")
        return real(backend_id)

    def clock() -> float:
        events.append("clock")
        return 1234.0

    monkeypatch.setattr(site_sweep, "_live_workdirs", live)

    site_sweep._sweep_backends(site_sweep.plan_sweep(), clock)

    assert events[0] == "clock"
    assert events.index("clock") < events.index("live")
    assert {c["now"] for c in _FakeTransport.calls} == {1234}


def test_a_failing_backend_is_logged_and_does_not_fail_the_phase(
    z3, caplog: pytest.LogCaptureFixture
) -> None:
    _FakeTransport.fail = True

    result = _hub_sweep()

    assert result.ran is True
    assert "backend z3 failed" in caplog.text
    assert "backend other failed" in caplog.text


class _FakeSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    type: Literal["fake"]
    default: bool = False


class _FakeKind(BackendKind):
    """A kind added through the holder alone: no other module names it."""

    name: ClassVar[str] = "fake"
    spec: ClassVar[type[BaseModel]] = _FakeSettings
    caps: ClassVar[Caps] = Caps(remote_cache=True, file_configured=True)

    def __init__(self, backend: FakeComputeBackend) -> None:
        self.backend = backend
        self.swept: list[tuple[str, list[Path], float | None]] = []

    def build(self, row: ComputeBackendRow, spec: _FakeSettings) -> FakeComputeBackend:
        return self.backend

    def meter(self, row: ComputeBackendRow) -> MeterSpec:
        return MeterSpec(Meter.COMPUTE, "fake-resource", UsageSource.BACKEND)

    def sweep(self, spec, workdirs, plan, now) -> tuple[int, str | None]:
        self.swept.append((spec.name, list(workdirs), now))
        return 3, None


def test_a_kind_added_through_the_holder_is_resolved_metered_and_swept(
    hub_world, tmp_path: Path
) -> None:
    db, project = hub_world
    backends = tmp_path / "backends.yaml"
    backends.write_text("backends:\n  - {name: lab, type: fake}\n")
    settings_override(runs={"backends_file": str(backends)})
    kind = _FakeKind(FakeComputeBackend())
    kinds.install({"fake": kind})
    row = ComputeBackendRow(name="lab", type="fake", is_active=True)
    db.add(row)
    db.commit()
    run = add_live_run(db, project, RunStatus.RUNNING, backend=row)
    run.user_id = db.scalars(select(User.id)).first()
    db.commit()

    assert resolve_backend(row) is kind.backend

    sample = UsageSample(job_id="j1", unit="core_second", quantity=5, watermark=5)
    assert record_run_samples(db, run, [sample]) == 1
    entry = db.scalars(select(LedgerEntry)).one()
    assert (entry.meter, entry.resource) == (Meter.COMPUTE, "fake-resource")

    result = _hub_sweep()

    assert result.z3_deleted == 3
    assert [(n, w) for n, w, _now in kind.swept] == [("lab", [project_dir(project)])]
