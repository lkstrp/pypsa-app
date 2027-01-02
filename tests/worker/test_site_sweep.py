"""The hub's site sweep phase: demotes tier objects, never drops a workdir."""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Literal

import pytest
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import select

from pypsa_app.backend.database import (
    SweepLock,
    new_session,
    try_advisory_xact_lock,
)
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    ComputeBackendRow,
    LedgerEntry,
    MessageStatus,
    Meter,
    Project,
    Run,
    RunDelivery,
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
from runner._sitesweep import DAY_S, HUB_OWNED_MARKER
from runner._transports.site_sweep import SweepReport
from runner._views import VIEWS_DIRNAME, ViewRoot, build_views
from runner.contentstore import DirectoryStore
from runner.pixi import ENV_READY_FILE, PixiLayout, lock_hash
from runner.plugin.pypsa_app_snapshot._uses import touch_use
from runner.sitetier import tier_root
from tests.support.fakes.compute import FakeComputeBackend
from tests.support.hubstore import hub_bucket
from tests.support.settings import settings_override
from tests.support.workdir import add_live_run, link_cached_output, materialize

if TYPE_CHECKING:
    import uuid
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


def _project(db: Session, name: str) -> Project:
    project = Project(name=name)
    db.add(project)
    db.commit()
    project_dir(project).mkdir(parents=True, exist_ok=True)
    return project


def _control(project: Project, run: Run) -> Path:
    control = project_dir(project) / ".pypsa-app/runs" / str(run.id)
    control.mkdir(parents=True)
    return control


def _propose(project: Project, run: Run, digest: str) -> None:
    body = json.dumps({"files": [{"hash": digest}]})
    _control(project, run).joinpath("proposal.json").write_text(body)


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
    # An exec host sharing the volumes leaves them to this sweep.
    assert (projects_dir() / HUB_OWNED_MARKER).exists()
    assert (store_dir() / HUB_OWNED_MARKER).exists()
    assert not _object(digest).exists()
    link = project_dir(project) / "results/net.nc"
    assert link.is_symlink()
    assert not link.exists()
    assert project_dir(project).is_dir()
    with open_workdir_file(project, "results/net.nc") as f:
        assert f.read() == data
    assert _object(digest).exists()


def test_only_objects_no_live_work_needs_are_demoted(hub_world) -> None:
    db, _project = hub_world
    user = db.scalars(select(User)).one()

    def project_with_object(name: str) -> tuple[Project, str]:
        project = Project(name=name, workflow_sha="b" * 40)
        db.add(project)
        db.commit()
        db.refresh(project)
        materialize(project)
        return project, _linked(project, "results/net.nc", name.encode())

    objects: dict[str, str] = {}

    def add(name: str) -> Project:
        project, objects[name] = project_with_object(name)
        return project

    add("idle")
    add_live_run(db, add("settled run"), RunStatus.COMPLETED)
    stale = add("settled proposal")
    done = add_live_run(db, stale, RunStatus.COMPLETED)
    (project_dir(stale) / "results/net.nc").unlink()
    _propose(stale, done, objects["settled proposal"])
    add_live_run(db, add("running run"), RunStatus.RUNNING)
    add_live_run(
        db, add("unpublished run"), RunStatus.COMPLETED, delivery=RunDelivery.PENDING
    )
    session = AgentSession(project_id=add("open turn").id, user_id=user.id)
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
    db.add(
        StorePublishRequest(
            project_id=add("pending publish").id, cause=SnapshotCause.WRITE
        )
    )
    db.commit()
    proposer = add("undelivered proposal")
    (project_dir(proposer) / "results/net.nc").unlink()
    pending = add_live_run(
        db, proposer, RunStatus.COMPLETED, delivery=RunDelivery.PENDING
    )
    _propose(proposer, pending, objects["undelivered proposal"])

    result = _hub_sweep()

    demoted = {name for name, digest in objects.items() if not _object(digest).exists()}
    assert demoted == {"idle", "settled run", "settled proposal"}
    assert result.objects_deleted == 3


def test_an_unreadable_proposal_keeps_only_its_workdirs_links(
    hub_world, caplog: pytest.LogCaptureFixture
) -> None:
    db, project = hub_world
    linked = _linked(project, "a.nc", b"x")
    other = _project(db, "other")
    idle = _linked(other, "a.nc", b"y")
    run = add_live_run(db, project, RunStatus.COMPLETED, delivery=RunDelivery.PENDING)
    _control(project, run).joinpath("proposal.json").write_text("{not json")

    _hub_sweep()

    assert _object(linked).exists()
    assert not _object(idle).exists()
    assert str(project_dir(project)) in caplog.text


def test_a_run_admitted_after_the_plan_keeps_its_links(
    hub_world, at_checkpoint
) -> None:
    db, project = hub_world
    # A tier over its cap, so the least recently used object goes.
    settings_override(store={"site_cap_bytes": 0})
    digest = _linked(project, "results/net.nc", b"input")
    now = time.time() + 2 * DAY_S

    def admit() -> None:
        # A run is admitted and its workdir restored before `sweep()` reads its clock.
        add_live_run(db, project, RunStatus.RUNNING)
        touch_use(_tier(), digest, now=now - 1)

    at_checkpoint("worker.site_sweep.planned", admit)

    site_sweep.site_sweep(now=now)

    assert _object(digest).exists(), "a live run's linked blob was evicted"
    assert (project_dir(project) / "results/net.nc").exists()


def test_a_proposal_of_a_run_admitted_after_the_plan_is_kept(
    hub_world, at_checkpoint
) -> None:
    db, project = hub_world
    digest = _linked(project, "results/net.nc", b"output")
    (project_dir(project) / "results/net.nc").unlink()

    def admit() -> None:
        run = add_live_run(db, project, RunStatus.RUNNING)
        _propose(project, run, digest)

    at_checkpoint("worker.site_sweep.planned", admit)

    _hub_sweep()

    assert _object(digest).exists()


def test_a_live_runs_job_storage_is_left_alone(hub_world) -> None:
    db, project = hub_world
    live = add_live_run(db, project, RunStatus.RUNNING)
    done = add_live_run(db, project, RunStatus.COMPLETED)
    scratch = {}
    for run in (live, done):
        scratch[run.id] = _tier() / "storage" / str(run.id) / "partial.nc"
        scratch[run.id].parent.mkdir(parents=True)
        scratch[run.id].write_bytes(b"x")

    _hub_sweep()

    assert scratch[live.id].exists()
    assert not scratch[done.id].exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a 000 directory")
def test_an_unreadable_subdirectory_of_a_live_workdir_keeps_the_readable_links(
    hub_world,
) -> None:
    db, project = hub_world
    readable = _linked(project, "results/net.nc", b"readable")
    hidden_digest = _linked(project, "resources/input.nc", b"hidden")
    idle = _linked(_project(db, "other"), "a.nc", b"idle")
    add_live_run(db, project, RunStatus.RUNNING)
    hidden = project_dir(project) / "resources"
    hidden.chmod(0)
    try:
        _hub_sweep()
    finally:
        hidden.chmod(0o755)

    assert _object(readable).exists()
    assert not _object(hidden_digest).exists()
    assert not _object(idle).exists()


@pytest.mark.parametrize("broken", ["proposal", "lock", "manifest"])
def test_one_broken_project_costs_only_itself(
    hub_world, broken: str, caplog: pytest.LogCaptureFixture
) -> None:
    db, project = hub_world
    others = [_project(db, name) for name in ("second", "third")]
    linked = [_linked(p, "a.nc", p.name.encode()) for p in (project, *others)]
    envs = []
    for other in others:
        (project_dir(other) / "pixi.lock").write_text(f"version: 6 # {other.name}\n")
        envs.append(_env(lock_hash(project_dir(other))))
    stale = _env("b" * 64)
    workdir = project_dir(project)
    if broken == "proposal":
        run = add_live_run(db, project, RunStatus.RUNNING)
        _control(project, run).joinpath("proposal.json").write_text("[")
    else:
        (workdir / "pixi.lock").write_text("version: 6\n")
        name = "pixi.lock" if broken == "lock" else "pixi.toml"
        (workdir / name).unlink(missing_ok=True)
        (workdir / name).symlink_to("/dev/null")

    _hub_sweep()

    assert [_object(d).exists() for d in linked] == [broken == "proposal", False, False]
    assert all(env.exists() for env in envs)
    assert not stale.exists()
    assert str(workdir) in caplog.text


def test_a_project_broken_in_every_way_leaves_the_others_cleaned(
    hub_world, caplog: pytest.LogCaptureFixture
) -> None:
    db, project = hub_world
    settings_override(store={"sweep_interval_seconds": 3600})
    projects = [project, _project(db, "second"), _project(db, "third")]
    objects, links, envs = [], [], []
    store = ViewRoot("store", store_dir())
    for i, p in enumerate(projects):
        objects.append(_object(_linked(p, "a.nc", p.name.encode())))
        view = build_views(project_dir(p), [store])[store.root]
        links.append(view / objects[-1].relative_to(store.root.resolve()))
        envs.append(_env(str(i) * 64))
    assert all(link.exists() for link in links)
    workdir = project_dir(project)
    control = _control(project, add_live_run(db, project, RunStatus.RUNNING))
    (control / "proposal.json").write_text("not json")
    (control / "exitcode").mkdir()
    (workdir / "pixi.toml").write_text("[[[")
    (workdir / "pixi.lock").write_text("version: 6\n")

    assert _hub_sweep().ran is True

    assert [o.exists() for o in objects] == [True, False, False]
    assert [link.exists() for link in links] == [True, False, False]
    assert not any(env.exists() for env in envs)
    assert f"unreadable pixi lock in workdir {workdir}" in caplog.text
    assert "step failed" not in caplog.text
    assert _hub_sweep().ran is False


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a 000 directory")
def test_a_workdir_that_cannot_be_statted_costs_only_itself(
    hub_world, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    db, project = hub_world
    others = [project, _project(db, "second")]
    linked = [_linked(p, "a.nc", p.name.encode()) for p in others]
    stale = _env("b" * 64)
    locked = tmp_path / "locked"
    (locked / "wd").mkdir(parents=True)
    db.add(Project(name="third", path=str(locked / "wd")))
    db.commit()
    locked.chmod(0)
    try:
        _hub_sweep()
    finally:
        locked.chmod(0o755)

    assert not any(_object(d).exists() for d in linked)
    assert not stale.exists()
    assert str(locked / "wd") in caplog.text


def test_a_failing_tier_step_leaves_the_others_running(
    hub_world, at_checkpoint, caplog: pytest.LogCaptureFixture
) -> None:
    _db, project = hub_world
    _linked(project, "a.nc", b"x")
    stale = _env("b" * 64)

    def fail() -> None:
        raise RuntimeError

    at_checkpoint("runner.sitesweep.object_rechecking", fail)

    result = _hub_sweep()

    assert "the tier step failed" in caplog.text
    assert result.envs_removed == 1
    assert not stale.exists()


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}, {"mode": "server"}])
def test_a_deleted_projects_view_goes(world) -> None:
    gone = store_dir() / "gone"
    gone.mkdir(parents=True)
    views = store_dir() / VIEWS_DIRNAME
    views.mkdir()
    (views / ("a" * 16)).mkdir()
    (views / f"{'a' * 16}.lock").write_text(str(gone))
    gone.rmdir()

    site_sweep.site_sweep()

    assert not (views / ("a" * 16)).exists()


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


def test_the_pass_is_stamped_and_locked_while_it_runs(hub_world, at_checkpoint) -> None:
    settings_override(store={"sweep_interval_seconds": 3600})
    seen = []

    def look() -> None:
        with new_session() as other:
            state = other.get(StoreGcState, 2)
            won = try_advisory_xact_lock(other, SweepLock.SITE_SWEEP)
            sqlite = other.get_bind().dialect.name == "sqlite"
            seen.append((state is not None, won is sqlite, _hub_sweep().ran))

    at_checkpoint("worker.site_sweep.planned", look)

    _hub_sweep()

    assert seen == [(True, True, False)]


def test_the_phase_is_paced_and_stamps_after_a_failure(
    hub_world, at_checkpoint
) -> None:
    db, _project = hub_world
    settings_override(store={"sweep_interval_seconds": 3600})
    assert _hub_sweep().ran is True
    assert _hub_sweep().ran is False

    db.query(StoreGcState).filter_by(id=2).delete()
    db.commit()

    def fail() -> None:
        raise RuntimeError

    at_checkpoint("worker.site_sweep.planned", fail)
    with pytest.raises(RuntimeError):
        _hub_sweep()
    assert _hub_sweep().ran is False


class _FakeTransport:
    """Records what the sweep hands the login node."""

    calls: ClassVar[list[dict]] = []
    fail = False

    async def mirror_of(self, project: str) -> str:
        return f"/remote/{project}"

    async def sweep(self, protect_mirrors, keep_envs, budget, **limits):
        if _FakeTransport.fail:
            msg = "ssh is down"
            raise TransportError(msg)
        _FakeTransport.calls.append(
            {"mirrors": sorted(protect_mirrors), "envs": keep_envs, **limits}
        )
        return SweepReport(objects=1)


def _fake_transport(spec, project_id: uuid.UUID | None) -> _FakeTransport:
    assert project_id is None, "a sweep is bound to no project"
    return _FakeTransport()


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
                SlurmSshKind(transport_for=_fake_transport),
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
        db,
        unpublished,
        RunStatus.COMPLETED,
        backend=rows["z3"],
        delivery=RunDelivery.PENDING,
    )
    add_live_run(
        db, settled, RunStatus.COMPLETED, backend=rows["z3"], delivery=RunDelivery.DONE
    )
    add_live_run(db, elsewhere, RunStatus.RUNNING, backend=rows["other"])
    (project_dir(project) / "pixi.toml").write_text("[project]\nname='x'\n")
    (project_dir(project) / "pixi.lock").write_text("version: 6\n")
    keep = lock_hash(project_dir(project))

    result = _hub_sweep()

    by_cap = {c["cap_bytes"]: c for c in _FakeTransport.calls}
    z3_call = by_cap[2 * 1024 * 1024]
    assert z3_call["mirrors"] == sorted(
        f"/remote/{p.id}" for p in (project, unpublished, elsewhere)
    )
    assert keep in z3_call["envs"]
    assert z3_call["idle_days"] == 5
    assert by_cap[None]["mirrors"] == z3_call["mirrors"]
    assert by_cap[None]["idle_days"] == 14
    assert result.z3_deleted == 2


def test_a_live_project_whose_folder_is_gone_keeps_its_mirror(z3) -> None:
    db, _project, rows = z3
    gone = Project(name="gone", path="/nowhere/model")
    db.add(gone)
    db.flush()
    add_live_run(db, gone, RunStatus.RUNNING, backend=rows["z3"])

    _hub_sweep()

    mirrors = [c["mirrors"] for c in _FakeTransport.calls]
    assert mirrors == [[f"/remote/{gone.id}"]] * 2


def test_a_run_admitted_at_the_clock_read_is_protected(z3) -> None:
    db, _project, rows = z3
    late = Project(name="late")
    db.add(late)
    db.flush()
    project_dir(late).mkdir(parents=True, exist_ok=True)

    def clock() -> float:
        # A run admitted as the clock is read stamps later than the sweep's start,
        # so the live workdirs read after the clock must include it.
        if not _FakeTransport.calls:
            add_live_run(db, late, RunStatus.RUNNING, backend=rows["z3"])
        return 1234.0

    site_sweep._sweep_backends(site_sweep.plan_sweep(), clock)

    late_mirror = f"/remote/{late.id}"
    assert all(late_mirror in c["mirrors"] for c in _FakeTransport.calls)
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
        self.swept: list[tuple[str, list[uuid.UUID], float | None]] = []

    def build(
        self, row: ComputeBackendRow, spec: _FakeSettings, project_id: uuid.UUID
    ) -> FakeComputeBackend:
        return self.backend

    def meter(self, row: ComputeBackendRow) -> MeterSpec:
        return MeterSpec(Meter.COMPUTE, "fake-resource", UsageSource.BACKEND)

    def sweep(self, spec, project_ids, plan, now) -> tuple[int, str | None]:
        self.swept.append((spec.name, list(project_ids), now))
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

    assert resolve_backend(row, project.id) is kind.backend

    sample = UsageSample(job_id="j1", unit="core_second", quantity=5)
    assert record_run_samples(db, run, [sample]) == 1
    db.commit()
    entry = db.scalars(select(LedgerEntry)).one()
    assert (entry.meter, entry.resource) == (Meter.COMPUTE, "fake-resource")

    result = _hub_sweep()

    assert result.z3_deleted == 3
    assert [(n, w) for n, w, _now in kind.swept] == [("lab", [project.id])]
