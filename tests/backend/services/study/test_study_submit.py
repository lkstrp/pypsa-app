"""Submitting a study's bundle: the gate, the config, the run and its row."""

from __future__ import annotations

import os
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml
from sqlalchemy import select

import pypsa_app.backend.jobs as jobs_module
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import (
    ConflictError,
    ForbiddenError,
    PublishPendingError,
    UnprocessableError,
)
from pypsa_app.backend.models import (
    AgentMonitor,
    AgentSession,
    ConfigRevision,
    MonitorKind,
    MonitorState,
    Project,
    ProjectRole,
    Run,
    StorePublishRequest,
    Study,
    StudyRun,
    User,
    utcnow,
)
from pypsa_app.backend.schemas.study import BundleReview, ReviewFinding
from pypsa_app.backend.services.assistant.turn_actions import submit_session_bundle
from pypsa_app.backend.services.configs.resolve import (
    resolve_revision,
    revision_overlay,
)
from pypsa_app.backend.services.projects import publish as hub
from pypsa_app.backend.services.runs.dispatch import RunCreateParams, dispatch_run
from pypsa_app.backend.services.study.lifecycle import open_study_of
from pypsa_app.backend.services.study.review import bundle_hash, fold_for_review
from pypsa_app.backend.services.study.submit import submit_bundle
from pypsa_app.backend.workdir.paths import (
    WorkflowNotReadyError,
    has_workflow,
    project_dir,
    run_configfile,
)
from pypsa_app.worker.jobs.run import RunSpec, write_run_config
from tests.support.agent_monitors import add_run
from tests.support.configs import add_config
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend
from tests.support.git import git
from tests.support.hubstore import hub_bucket
from tests.support.knowledge import FIXTURE_TREE
from tests.support.settings import settings_override
from tests.support.study import (
    CORE_SPECS,
    FIXTURE_URL,
    GOOD_SPECS,
    add_backend,
    bundle_doc,
    local_git_repo,
    registered_project,
    settle_all,
    study_for,
)
from tests.support.users import editor_access
from tests.support.workdir import put_file

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

# What the pypsa-eur profile renders to for the fixture workdir's config.
COMPOSED_TARGET = "resources/test/networks/composed_2050.nc"
RENDERED_TARGET = "results/test/networks/solved_2050.nc"
SPECS_CITATION = {"book": "specs", "card": "extraction", "rung": "L0"}

_PIXI_SHIM = """#!/bin/bash
if [ "$2" = "python" ]; then
  exit 0
fi
echo "snakemake starting"
echo "snakemake done"
exit 0
"""


@pytest.fixture
def pixi(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    shim = bindir / "pixi"
    shim.write_text(_PIXI_SHIM)
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    """Applied on both database legs, so `db`-only tests run in this mode too."""
    return {
        "mode": "server",
        "knowledge_dir": str(FIXTURE_TREE),
        "default_model": "alpha",
    }


def _study(
    db: Session,
    tmp_path: Path,
    bundle: dict[str, Any] | None = None,
    *,
    workflow_url: str | None = None,
    specs: dict[str, Any] | None = None,
    repo: Path | None = None,
) -> tuple[User, Project, AgentSession, Study]:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = repo or local_git_repo(tmp_path)
    if workflow_url is None:
        project = registered_project(db, user, repo)
    else:
        project = registered_project(db, user, repo, workflow_url=workflow_url)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    study = settle_all(
        db, study_for(db, session), GOOD_SPECS if specs is None else specs
    )
    study.bundle = bundle_doc() if bundle is None else bundle
    db.commit()
    return user, project, session, study


def _unprofiled(
    db: Session, tmp_path: Path, **invocation: Any
) -> tuple[User, Project, AgentSession, Study]:
    doc = bundle_doc(
        model="workflow",
        justified_by=SPECS_CITATION,
        invocation=invocation or None,
    )
    return _study(db, tmp_path, doc, workflow_url=FIXTURE_URL, specs=CORE_SPECS)


def test_a_review_fold_requests_a_publish_for_its_config_write(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, _study_row = _study(db, tmp_path)

    fold = fold_for_review(db, editor_access(project, user), session)

    assert not fold.fails
    db.expire_all()
    assert db.scalars(select(StorePublishRequest.cause)).all() == ["write"]


async def test_submit_dispatches_a_run_with_the_folded_config(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, study = _study(db, tmp_path)
    backend = add_backend(db)

    submitted = await submit_bundle(
        db,
        editor_access(project, user),
        session,
        backend=backend.name,
        require_review=False,
    )
    run = submitted.run

    assert submitted.ordinal == 1
    assert run.study_id == study.id
    assert run.agent_session_id == session.id
    assert run.configfile == f"study-{str(session.id)[:8]}"
    assert run.snakemake_args == [
        COMPOSED_TARGET,
        RENDERED_TARGET,
        "cell_capacity_factors",
        "availability_rasters",
    ]
    assert submitted.spec.targets == [
        COMPOSED_TARGET,
        RENDERED_TARGET,
        "cell_capacity_factors",
        "availability_rasters",
    ]

    revision = db.get(ConfigRevision, run.config_revision_id)
    assert revision is not None
    assert {e["path"] for e in revision.change_set} >= {
        "renewable.onwind.capacity_per_sqkm",
        "solving.solver.name",
    }
    assert {e["author_kind"] for e in revision.change_set} == {"assistant"}
    cfg = resolve_revision(db, revision).resolved
    assert cfg["renewable"]["onwind"]["capacity_per_sqkm"] == 4.0
    assert cfg["solving"]["solver"]["name"] == "highs"


async def test_a_config_change_wins_over_the_profiles_base_config(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    extra = {
        "key": "solving.solver.name",
        "value": "cbc",
        "justified_by": {"book": "generation_conversion", "card": "wind", "rung": "L1"},
    }
    user, project, session, _ = _study(db, tmp_path, bundle_doc(extra_changes=[extra]))

    submitted = await submit_bundle(
        db,
        editor_access(project, user),
        session,
        backend=add_backend(db).name,
        require_review=False,
    )

    cfg = yaml.safe_load(submitted.spec.config_text)
    assert cfg["solving"]["solver"]["name"] == "cbc"
    assert cfg["solving"]["solver"]["options"] == "highs-default"
    assert cfg["renewable"]["onwind"]["capacity_per_sqkm"] == 4.0


async def test_the_run_config_leaves_the_installed_config_in_effect(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, _ = _study(db, tmp_path)
    (Path(project.path) / "config" / "config.yaml").write_text("run:\n  name: foo\n")

    submitted = await submit_bundle(
        db,
        editor_access(project, user),
        session,
        backend=add_backend(db).name,
        require_review=False,
    )

    # Targets render against the installed file, and the run's configfile keeps
    # out of its way, so Snakemake produces what the targets name.
    assert "results/foo/networks/solved_2050.nc" in submitted.run.snakemake_args
    revision = db.get(ConfigRevision, submitted.run.config_revision_id)
    assert "run" not in revision_overlay(db, revision)


async def test_the_study_run_row_carries_the_snapshot_verify_and_trigger(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, study = _study(db, tmp_path)
    access = editor_access(project, user)
    backend = add_backend(db)

    first = await submit_bundle(
        db, access, session, backend=backend.name, require_review=False
    )

    row = db.get(StudyRun, first.run.id)
    assert row is not None
    assert row.study_id == study.id
    assert row.bundle == study.bundle
    assert row.trigger is None
    assert row.verdict is None
    assert row.submitted_at is not None
    assert row.verify == [
        {"stage": "prepared", "path": COMPOSED_TARGET},
        {"stage": "solved", "path": RENDERED_TARGET},
    ]

    study.bundle = bundle_doc(
        value=5.0,
        trigger={"kind": "sensitivity", "prior_run_id": str(first.run.id)},
    )
    db.commit()
    second = await submit_bundle(
        db, access, session, backend=backend.name, require_review=False
    )

    assert second.ordinal == 2
    assert second.run.id != first.run.id
    assert second.run.study_id == study.id
    second_row = db.get(StudyRun, second.run.id)
    assert second_row is not None
    assert second_row.trigger == "sensitivity"
    assert second_row.bundle["changes"][0]["value"] == 5.0
    # The first row keeps the bundle it was submitted with.
    db.refresh(row)
    assert row.bundle["changes"][0]["value"] == 4.0


async def test_the_second_submission_without_a_trigger_is_refused(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, _ = _study(db, tmp_path)
    access = editor_access(project, user)
    backend = add_backend(db)
    await submit_bundle(db, access, session, backend=backend.name, require_review=False)

    with pytest.raises(UnprocessableError, match="trigger-missing"):
        await submit_bundle(
            db, access, session, backend=backend.name, require_review=False
        )

    assert len(db.scalars(select(Run)).all()) == 1


async def test_a_failing_gate_dispatches_nothing(db: Session, tmp_path: Path) -> None:
    cited = {"book": "generation_conversion", "card": "nope", "rung": "L1"}
    user, project, session, _ = _study(db, tmp_path, bundle_doc(justified_by=cited))

    with pytest.raises(UnprocessableError, match="citation-unresolvable"):
        await submit_bundle(
            db,
            editor_access(project, user),
            session,
            backend=add_backend(db).name,
            require_review=False,
        )

    assert db.scalars(select(Run)).all() == []
    assert db.scalars(select(StudyRun)).all() == []
    assert not (
        project_dir(project) / ".pypsa-app" / "sessions" / str(session.id) / "runs"
    ).exists()


async def test_no_draft_dispatches_nothing(db: Session, tmp_path: Path) -> None:
    user, project, session, study = _study(db, tmp_path)
    study.bundle = None
    db.commit()

    with pytest.raises(UnprocessableError, match="bundle-missing"):
        await submit_bundle(
            db,
            editor_access(project, user),
            session,
            backend=add_backend(db).name,
            require_review=False,
        )

    assert db.scalars(select(Run)).all() == []


async def test_a_study_lands_on_the_named_cluster(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, _ = _study(db, tmp_path)
    add_backend(db)
    cluster = add_backend(db, name="remote", local=False)
    install_fake_backend(FakeComputeBackend())

    submitted = await submit_bundle(
        db,
        editor_access(project, user),
        session,
        backend="remote",
        require_review=False,
    )

    assert submitted.run.backend_id == cluster.id


async def test_an_inactive_named_backend_leaves_nothing_behind(
    db: Session, tmp_path: Path
) -> None:
    user, project, session, _ = _study(db, tmp_path)
    add_backend(db)
    add_backend(db, name="remote", local=False).is_active = False
    db.commit()

    with pytest.raises(ForbiddenError, match="access to the requested backend"):
        await submit_bundle(
            db,
            editor_access(project, user),
            session,
            backend="remote",
            require_review=False,
        )

    _assert_nothing_submitted(db, project, session)
    assert db.scalars(select(Run)).all() == []


async def test_a_publish_pending_project_leaves_nothing_behind(
    db: Session, tmp_path: Path
) -> None:
    user, project, session, _ = _study(db, tmp_path)
    add_run(db, project=project).published = False
    db.commit()

    with pytest.raises(PublishPendingError):
        await submit_bundle(
            db,
            editor_access(project, user),
            session,
            backend=add_backend(db).name,
            require_review=False,
        )

    assert len(db.scalars(select(Run)).all()) == 1
    _assert_nothing_submitted(db, project, session)


def _int_year_repo(tmp_path: Path) -> Path:
    """The fixture repo with the changed key's default keyed by int years."""
    repo = local_git_repo(tmp_path)
    default_path = repo / "config" / "config.default.yaml"
    default = yaml.safe_load(default_path.read_text())
    default["renewable"]["onwind"]["capacity_per_sqkm"] = {2030: 3.0, 2050: 3.0}
    default_path.write_text(yaml.safe_dump(default))
    for args in (["git", "add", "-A"], ["git", "commit", "-q", "--amend", "--no-edit"]):
        subprocess.run(args, cwd=repo, check=True, capture_output=True)
    return repo


async def test_the_worker_config_keeps_the_int_year_keys_of_a_mapping_change(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, _ = _study(
        db, tmp_path, bundle_doc(value={"2050": 4.0}), repo=_int_year_repo(tmp_path)
    )

    submitted = await submit_bundle(
        db,
        editor_access(project, user),
        session,
        backend=add_backend(db).name,
        require_review=False,
    )

    # A string '2050' beside the default's int keys breaks snakemake's param hashing.
    cfg = _worker_config(project, submitted.run)
    assert cfg["renewable"]["onwind"]["capacity_per_sqkm"] == {2050: 4.0}


def _worker_config(project: Project, run: Run) -> dict[str, Any]:
    """What the run job writes as the run's configfile into the workdir it runs in."""
    write_run_config(
        RunSpec(
            run_id=run.id,
            project_id=project.id,
            backend_id=run.backend_id,
            backend_name="b",
            workdir=project_dir(project),
            in_place=False,
            workflow_url=run.workflow,
            configfile=run_configfile(run.id),
            snakemake_args=None,
            keep=[],
            config_revision_id=run.config_revision_id,
        )
    )
    return yaml.safe_load((project_dir(project) / run_configfile(run.id)).read_text())


def _assert_nothing_submitted(
    db: Session, project: Project, session: AgentSession
) -> None:
    assert db.scalars(select(StudyRun)).all() == []
    assert not (
        project_dir(project) / ".pypsa-app" / "sessions" / str(session.id) / "runs"
    ).exists()


async def test_a_cold_provisioned_workdir_is_restored_before_it_submits(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pixi: None
) -> None:
    user, project, session, _ = _study(db, tmp_path)
    checkout = Path(project.path)
    project.path = None
    project.workflow_sha = git("rev-parse", "HEAD", cwd=checkout)
    db.commit()
    shutil.copytree(checkout, project_dir(project))
    for _ in hub_bucket(monkeypatch):
        hub.request_publish(db, project.id, cause="write")
        db.commit()
        assert hub.publish_project(project.id).version is not None
        db.refresh(project)
        shutil.rmtree(project_dir(project))
        assert not has_workflow(project)

        submitted = await submit_bundle(
            db,
            editor_access(project, user),
            session,
            backend=add_backend(db).name,
            require_review=False,
        )

        assert submitted.run.workflow == project.workflow_url
        assert has_workflow(project)
        assert _worker_config(project, submitted.run)["renewable"] == {
            "onwind": {"capacity_per_sqkm": 4.0}
        }


async def test_a_local_study_on_a_lazily_restored_workdir_writes_its_config(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pixi: None
) -> None:
    settings_override(mode="server", store_lazy_min_bytes=100)
    user, project, session, _ = _study(db, tmp_path)
    checkout = Path(project.path)
    project.path = None
    project.workflow_sha = git("rev-parse", "HEAD", cwd=checkout)
    db.commit()
    shutil.copytree(checkout, project_dir(project))
    put_file(project, "big.nc", b"b" * 500)
    for _ in hub_bucket(monkeypatch):
        hub.request_publish(db, project.id, cause="write")
        db.commit()
        assert hub.publish_project(project.id).version is not None
        db.refresh(project)
        shutil.rmtree(project_dir(project))
        hub.ensure_current(project.id)
        big = project_dir(project) / "big.nc"
        assert big.is_symlink()
        assert not big.exists()

        submitted = await submit_bundle(
            db,
            editor_access(project, user),
            session,
            backend=add_backend(db).name,
            require_review=False,
        )
        # The worker's eager restore of a shared workdir.
        hub.ensure_current(project.id, eager=True)

        assert big.exists()
        assert _worker_config(project, submitted.run)["renewable"] == {
            "onwind": {"capacity_per_sqkm": 4.0}
        }


async def test_submission_restore_keeps_an_unpublished_edit(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pixi: None
) -> None:
    settings_override(mode="server", store_lazy_min_bytes=100)
    user, project, session, _ = _study(db, tmp_path)
    checkout = Path(project.path)
    project.path = None
    project.workflow_sha = git("rev-parse", "HEAD", cwd=checkout)
    db.commit()
    shutil.copytree(checkout, project_dir(project))
    put_file(project, "big.nc", b"b" * 500)
    for _ in hub_bucket(monkeypatch):
        hub.request_publish(db, project.id, cause="write")
        db.commit()
        assert hub.publish_project(project.id).version is not None
        db.refresh(project)
        shutil.rmtree(project_dir(project))
        hub.ensure_current(project.id)
        # An editor's write that lands after the restore's hold check, before its
        # publish request.
        note = put_file(project, "notes.md", b"unpublished")

        await submit_bundle(
            db,
            editor_access(project, user),
            session,
            backend=add_backend(db).name,
            require_review=False,
        )
        hub.ensure_current(project.id, eager=True)

        assert note.read_bytes() == b"unpublished"


async def test_a_viewer_is_refused(db: Session, tmp_path: Path) -> None:
    user, project, session, _ = _study(db, tmp_path)

    with pytest.raises(ForbiddenError):
        await submit_bundle(
            db,
            editor_access(project, user, role=ProjectRole.VIEWER),
            session,
            backend=add_backend(db).name,
            require_review=False,
        )


async def test_a_provisioned_project_without_a_checkout_is_workflow_not_ready(
    db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    project = Project(name="p", workflow_url=FIXTURE_URL)
    db.add(project)
    db.commit()
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    study = settle_all(db, study_for(db, session), CORE_SPECS)
    study.bundle = bundle_doc(model="workflow", justified_by=SPECS_CITATION)
    db.commit()

    with pytest.raises(WorkflowNotReadyError):
        await submit_bundle(
            db,
            editor_access(project, user),
            session,
            backend=add_backend(db).name,
            require_review=False,
        )

    assert db.scalars(select(Run)).all() == []


async def test_a_registered_project_with_a_missing_directory_is_refused(
    db: Session, tmp_path: Path
) -> None:
    user, project, session, _ = _study(db, tmp_path)
    project.path = str(tmp_path / "gone")
    db.commit()

    with pytest.raises(ConflictError, match="project directory unavailable"):
        await submit_bundle(
            db,
            editor_access(project, user),
            session,
            backend=add_backend(db).name,
            require_review=False,
        )


async def test_the_run_keeps_what_the_layout_file_declares(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    repo = local_git_repo(tmp_path)
    (repo / "workdir-layout.yaml").write_text("keep: [/resources/]\n")
    user, project, session, _ = _study(db, tmp_path, repo=repo)

    submitted = await submit_bundle(
        db,
        editor_access(project, user),
        session,
        backend=add_backend(db).name,
        require_review=False,
    )

    assert RENDERED_TARGET in [v.path for v in submitted.spec.verify]
    assert submitted.run.keep == ["/resources/"]


async def test_without_a_layout_file_the_run_keeps_nothing(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, _ = _study(db, tmp_path)

    submitted = await submit_bundle(
        db,
        editor_access(project, user),
        session,
        backend=add_backend(db).name,
        require_review=False,
    )

    assert submitted.run.keep == []


async def test_an_unprofiled_project_has_no_targets_or_verify(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, _ = _unprofiled(db, tmp_path)

    submitted = await submit_bundle(
        db,
        editor_access(project, user),
        session,
        backend=add_backend(db).name,
        require_review=False,
    )

    assert submitted.spec.targets == []
    assert submitted.spec.verify == []
    assert yaml.safe_load(submitted.spec.config_text) == {
        "renewable": {"onwind": {"capacity_per_sqkm": 4.0}}
    }
    row = db.get(StudyRun, submitted.run.id)
    assert row is not None
    assert row.verify == []


async def test_an_unprofiled_project_renders_the_invocations_entries(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, _ = _unprofiled(
        db,
        tmp_path,
        extra_targets=["results/extra_{scenario.clusters}.nc"],
        verify_networks=[
            {"stage": "solved", "path": "results/n_{scenario.clusters}.nc"}
        ],
    )

    submitted = await submit_bundle(
        db,
        editor_access(project, user),
        session,
        backend=add_backend(db).name,
        require_review=False,
    )

    assert submitted.spec.targets == ["results/extra_5.nc"]
    assert [(v.stage, v.path) for v in submitted.spec.verify] == [
        ("solved", "results/n_5.nc")
    ]


async def test_the_study_run_row_rides_the_runs_own_commit(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user, project, _, study = _study(db, tmp_path)
    access = editor_access(project, user)
    backend = add_backend(db)
    run_id = uuid.uuid4()
    study_run = StudyRun(
        run_id=run_id,
        study_id=study.id,
        bundle=study.bundle,
        verify=[],
        submitted_at=utcnow(),
    )
    params = RunCreateParams(
        workflow=project.path,
        config=add_config(db, project, user),
        run_id=run_id,
        study_run=study_run,
    )

    run = await dispatch_run(db, access=access, backend=backend, params=params)

    with new_session() as fresh:
        stored = fresh.get(Run, run.id)
        assert stored is not None
        assert stored.study_id == study.id
        assert fresh.get(StudyRun, run.id) is not None


async def test_a_failed_dispatch_leaves_neither_the_run_nor_its_row(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user, project, _, study = _study(db, tmp_path)
    run_id = uuid.uuid4()
    study_run = StudyRun(
        run_id=run_id,
        study_id=study.id,
        bundle=study.bundle,
        verify=[],
        submitted_at=utcnow(),
    )

    def boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("enqueue failed")

    monkeypatch.setattr(jobs_module, "enqueue", boom)

    with pytest.raises(RuntimeError, match="enqueue failed"):
        await dispatch_run(
            db,
            access=editor_access(project, user),
            backend=add_backend(db),
            params=RunCreateParams(
                workflow=project.path,
                config=add_config(db, project, user),
                run_id=run_id,
                study_run=study_run,
            ),
        )
    db.rollback()

    with new_session() as fresh:
        assert fresh.get(Run, run_id) is None
        assert fresh.get(StudyRun, run_id) is None


# --- submit_session_bundle ------------------------------------------------------


async def test_session_submit_returns_the_run_and_arms_a_monitor(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, _ = _study(db, tmp_path)
    add_backend(db)

    body = await submit_session_bundle(
        db,
        editor_access(project, user),
        session,
        backend=None,
        require_review=False,
    )

    assert body.name == "bundle-o1"
    assert body.configfile == f"study-{str(session.id)[:8]}"
    assert RENDERED_TARGET in body.targets
    assert body.ref == f':run{{id="{body.run_id}"}}'
    with new_session() as fresh:
        monitor = fresh.get(AgentMonitor, body.monitor_id)
        assert monitor is not None
        assert monitor.session_id == session.id
        assert monitor.subject_id == body.run_id
        assert monitor.kind == MonitorKind.RUN
        assert monitor.name == "bundle-o1"
        assert monitor.state == MonitorState.ARMED
    assert open_study_of(db, session.id) is not None


async def test_session_submit_with_no_bundle_yet_is_refused(
    db: Session, tmp_path: Path
) -> None:
    user, project, session, study = _study(db, tmp_path)
    study.bundle = None
    db.commit()
    add_backend(db)

    with pytest.raises(UnprocessableError, match="bundle-missing"):
        await submit_session_bundle(
            db,
            editor_access(project, user),
            session,
            backend=None,
            require_review=False,
        )


async def test_session_submit_on_a_cluster_only_install_lands_on_the_cluster(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, _ = _study(db, tmp_path)
    cluster = add_backend(db, name="remote", local=False)
    install_fake_backend(FakeComputeBackend())

    body = await submit_session_bundle(
        db,
        editor_access(project, user),
        session,
        backend=None,
        require_review=False,
    )

    assert db.get(Run, body.run_id).backend_id == cluster.id


async def test_session_submit_beside_a_cluster_lands_on_local(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, _ = _study(db, tmp_path)
    local = add_backend(db)
    add_backend(db, name="zecm", local=False)
    install_fake_backend(FakeComputeBackend())

    body = await submit_session_bundle(
        db,
        editor_access(project, user),
        session,
        backend=None,
        require_review=False,
    )

    assert db.get(Run, body.run_id).backend_id == local.id


async def test_session_submit_naming_a_cluster_lands_on_it(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, _ = _study(db, tmp_path)
    add_backend(db)
    cluster = add_backend(db, name="zecm", local=False)
    install_fake_backend(FakeComputeBackend())

    body = await submit_session_bundle(
        db,
        editor_access(project, user),
        session,
        backend="zecm",
        require_review=False,
    )

    assert db.get(Run, body.run_id).backend_id == cluster.id


@pytest.mark.parametrize("workflow_error", [None, "clone failed"])
async def test_a_project_mid_clone_or_with_a_failed_clone_is_workflow_not_ready(
    db: Session, tmp_path: Path, workflow_error: str | None
) -> None:
    """The enqueue records `workflow_url` before any checkout (mid-clone or failed),
    so it can't gate."""
    user = db.scalar(select(User).where(User.username == "system"))
    project = Project(name="p", workflow_url=FIXTURE_URL, workflow_error=workflow_error)
    db.add(project)
    db.commit()
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()

    with pytest.raises(WorkflowNotReadyError):
        await submit_bundle(
            db,
            editor_access(project, user),
            session,
            backend=add_backend(db).name,
            require_review=False,
        )


# --- the review gate ------------------------------------------------------------


def _reviewed(study: Study, *findings: dict[str, Any], stale: bool = False) -> None:
    study.review = BundleReview(
        findings=[ReviewFinding(**f) for f in findings], plain_summary="ok"
    ).model_dump(mode="json")
    study.review_bundle_hash = "0" * 64 if stale else bundle_hash(study.bundle)


def _finding(severity: str, target: str = "frame") -> dict[str, Any]:
    return {
        "severity": severity,
        "target": target,
        "problem": "p",
        "evidence": "e",
    }


async def test_submit_with_exec_refuses_a_bundle_with_no_review(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, _ = _study(db, tmp_path)

    with pytest.raises(UnprocessableError, match="no review of this bundle"):
        await submit_bundle(
            db,
            editor_access(project, user),
            session,
            backend=add_backend(db).name,
            require_review=True,
        )

    assert db.scalars(select(Run)).all() == []


async def test_submit_with_exec_refuses_a_stale_review(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, study = _study(db, tmp_path)
    _reviewed(study, stale=True)
    db.commit()

    with pytest.raises(UnprocessableError, match="review is of an earlier bundle"):
        await submit_bundle(
            db,
            editor_access(project, user),
            session,
            backend=add_backend(db).name,
            require_review=True,
        )


async def test_submit_with_exec_refuses_an_open_blocking_finding(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, study = _study(db, tmp_path)
    _reviewed(study, _finding("blocking", "solver"), _finding("advisory"))
    db.commit()

    with pytest.raises(
        UnprocessableError, match=r"open blocking finding\(s\) on solver"
    ):
        await submit_bundle(
            db,
            editor_access(project, user),
            session,
            backend=add_backend(db).name,
            require_review=True,
        )


async def test_an_advisory_only_current_review_submits_and_the_run_carries_it(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, study = _study(db, tmp_path)
    _reviewed(study, _finding("advisory"))
    db.commit()

    submitted = await submit_bundle(
        db,
        editor_access(project, user),
        session,
        backend=add_backend(db).name,
        require_review=True,
    )

    row = db.get(StudyRun, submitted.run.id)
    assert row is not None
    assert row.review == study.review


async def test_submit_without_exec_proceeds_unreviewed(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, _ = _study(db, tmp_path)

    submitted = await submit_bundle(
        db,
        editor_access(project, user),
        session,
        backend=add_backend(db).name,
        require_review=False,
    )

    row = db.get(StudyRun, submitted.run.id)
    assert row is not None
    assert row.review is None
