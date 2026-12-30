"""Submitting a study's bundle: the gate, the config, the run and its row."""

from __future__ import annotations

import asyncio
import os
import shutil
import threading
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml
from sqlalchemy import event, select

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import (
    ConflictError,
    DeliveryPendingError,
    ForbiddenError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import (
    AgentMonitor,
    AgentSession,
    MonitorState,
    Project,
    ProjectRole,
    Run,
    RunDelivery,
    StorePublishRequest,
    Study,
    StudyRun,
    User,
    utcnow,
)
from pypsa_app.backend.schemas.study import BundleReview, ReviewFinding
from pypsa_app.backend.services.assistant.turn_actions import submit_session_bundle
from pypsa_app.backend.services.katalog import attach
from pypsa_app.backend.services.projects import publish as hub
from pypsa_app.backend.services.projects.project import current_workflow
from pypsa_app.backend.services.runs.dispatch import RunCreateParams, dispatch_run
from pypsa_app.backend.services.runs.folder import run_folder_for
from pypsa_app.backend.services.study.gate import gate
from pypsa_app.backend.services.study.lifecycle import open_study_of
from pypsa_app.backend.services.study.review import (
    bundle_hash,
    fold_for_review,
    review_refusal,
    reviewed_hash,
)
from pypsa_app.backend.services.study.submit import submit_bundle
from pypsa_app.backend.services.study.view import study_view
from pypsa_app.backend.workdir.paths import (
    WorkflowNotReadyError,
    has_workflow,
    project_dir,
    run_config_path,
    session_dir,
)
from tests.support.agent_monitors import add_run
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend
from tests.support.git import git
from tests.support.hubstore import hub_bucket, private_bucket  # noqa: F401
from tests.support.katalog import FakeKatalog, katalog, publish_reference  # noqa: F401
from tests.support.knowledge import FIXTURE_TREE
from tests.support.settings import EXEC_HOST_SETTINGS, settings_override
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


SPECS_CITATION = {"book": "specs", "card": "extraction"}

# What the pypsa-eur profile renders to for the fixture workdir's config.
COMPOSED_TARGET = "resources/test/networks/composed_2050.nc"
RENDERED_TARGET = "results/test/networks/solved_2050.nc"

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
        "app": {"knowledge_dir": str(FIXTURE_TREE), "default_model": "alpha"},
        **EXEC_HOST_SETTINGS,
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


async def _submit(
    db: Session,
    project: Project,
    user: User,
    session: AgentSession,
    *,
    backend: str | None = None,
    require_review: bool = False,
    access: Any = None,
) -> Any:
    return await submit_bundle(
        db,
        access or editor_access(project, user),
        session,
        backend=backend or add_backend(db).name,
        require_review=require_review,
    )


def _detach_workdir(db: Session, project: Project) -> None:
    """Drop the checkout path so the workdir comes from the store, not the repo."""
    checkout = Path(project.path)
    project.workflow_url = current_workflow(project).url
    project.path = None
    project.workflow_sha = "a" * 40
    db.commit()
    shutil.copytree(checkout, project_dir(project))


def _publish_and_clear(db: Session, project: Project) -> None:
    hub.request_publish(db, project.id, cause="write")
    db.commit()
    assert hub.publish_project(project.id).version is not None
    db.refresh(project)
    shutil.rmtree(project_dir(project))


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
    assert run.configfile == run_config_path(run.id)
    assert run.configfile == f"runs/{run.id}/config.yaml"
    assert run.snakemake_args == [
        "--",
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

    repo = Path(project.path)
    committed = git("show", f"{run.git_sha}:{run.configfile}", cwd=repo)
    cfg = yaml.safe_load(committed)
    assert cfg["renewable"]["onwind"]["capacity_per_sqkm"] == 4.0
    assert cfg["solving"]["solver"]["name"] == "highs"
    assert run.config_snapshot == submitted.spec.config_text
    assert committed == run.config_snapshot.strip()
    folder = run_folder_for(project, run.config_snapshot)
    assert folder
    assert git("log", "-1", "--format=%s", run.git_sha, cwd=repo) == f"Run {folder}"
    assert not (session_dir(project, session.id) / "runs").exists()


async def test_submit_gates_the_bundle_off_the_event_loop(
    db: Session, tmp_path: Path
) -> None:
    unread = bundle_doc(key="renewable.onwind.bogus")
    user, project, session, _study_row = _study(db, tmp_path, unread)
    backend = add_backend(db).name
    threads = set()

    def record(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        # Of a refused submission only the gate reads the prior runs.
        if "FROM study_runs" in statement:
            threads.add(threading.get_ident())

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        with pytest.raises(UnprocessableError):
            await _submit(db, project, user, session, backend=backend)
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert threads
    assert threading.get_ident() not in threads


async def test_the_study_run_row_carries_the_snapshot_verify_and_trigger(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, study = _study(db, tmp_path)
    backend = add_backend(db)

    first = await _submit(db, project, user, session, backend=backend.name)

    row = db.get(StudyRun, first.run.id)
    assert row is not None
    assert row.study_id == study.id
    assert row.bundle == study.bundle
    assert row.trigger is None
    assert row.review is None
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
    second = await _submit(db, project, user, session, backend=backend.name)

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


@pytest.mark.parametrize(
    ("bundle", "code"),
    [
        (
            bundle_doc(justified_by={"book": "generation_conversion", "card": "nope"}),
            "citation-unresolvable",
        ),
        (None, "bundle-missing"),
    ],
)
async def test_a_failing_gate_or_no_draft_dispatches_nothing(
    db: Session, tmp_path: Path, bundle: dict[str, Any] | None, code: str
) -> None:
    user, project, session, study = _study(db, tmp_path)
    study.bundle = bundle
    db.commit()

    with pytest.raises(UnprocessableError, match=code):
        await _submit(db, project, user, session)

    assert db.scalars(select(Run)).all() == []
    _assert_nothing_submitted(db, project)
    repo = Path(project.path)
    assert git("for-each-ref", "refs/pypsa-app/", cwd=repo) == ""


async def test_a_reference_that_cannot_be_read_dispatches_nothing(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    # Nothing answers there and no copy is stored.
    settings_override(katalog={"url": "http://127.0.0.1:9"})
    user, project, session, study = _study(db, tmp_path, bundle_doc(reference="base"))
    verdict = gate(db, study, project).verdict
    assert not verdict.failed, verdict.fail_lines()

    with pytest.raises(UnavailableError, match="try again"):
        await _submit(db, project, user, session)
    with pytest.raises(UnavailableError, match="try again"):
        fold_for_review(db, editor_access(project, user), session)

    _assert_nothing_submitted(db, project)


async def test_submit_reads_the_katalog_off_the_event_loop(
    db: Session,
    tmp_path: Path,
    katalog: FakeKatalog,  # noqa: F811
    private_bucket: None,  # noqa: F811
) -> None:
    publish_reference(katalog, tmp_path / "katalog")
    user, project, session, _ = _study(db, tmp_path, bundle_doc(reference="base"))
    loop = asyncio.get_running_loop()
    loop_answered: list[bool] = []

    def probe(_path: str) -> None:
        # The loop can only run this while the read is off it.
        ran = threading.Event()
        loop.call_soon_threadsafe(ran.set)
        loop_answered.append(ran.wait(2))

    katalog.on_request = probe

    with pytest.raises(UnprocessableError, match="reference-not-attached"):
        await _submit(db, project, user, session)

    assert loop_answered == [True]


async def test_submit_folds_the_references_config_under_the_changes(
    db: Session,
    tmp_path: Path,
    pixi: None,
    katalog: FakeKatalog,  # noqa: F811
    private_bucket: None,  # noqa: F811
) -> None:
    config = {"foresight": "myopic", "renewable": {"onwind": {"capacity_per_sqkm": 9}}}
    publish_reference(katalog, tmp_path / "katalog", config=config)
    user, project, session, _study_row = _study(
        db, tmp_path, bundle_doc(reference="base")
    )
    attach.attach_run(db, editor_access(project, user), "base")

    submitted = await _submit(db, project, user, session)

    folded = yaml.safe_load(submitted.spec.config_text)
    assert folded["foresight"] == "myopic"
    assert folded["renewable"]["onwind"]["capacity_per_sqkm"] == 4.0


async def test_an_inactive_named_backend_leaves_nothing_behind(
    db: Session, tmp_path: Path
) -> None:
    user, project, session, _ = _study(db, tmp_path)
    add_backend(db)
    add_backend(db, name="remote", kind="slurm-ssh").is_active = False
    db.commit()

    with pytest.raises(ForbiddenError, match="access to the requested backend"):
        await submit_bundle(
            db,
            editor_access(project, user),
            session,
            backend="remote",
            require_review=False,
        )

    _assert_nothing_submitted(db, project)
    assert db.scalars(select(Run)).all() == []


async def test_a_delivery_pending_project_leaves_nothing_behind(
    db: Session, tmp_path: Path
) -> None:
    user, project, session, _ = _study(db, tmp_path)
    add_run(db, project=project).delivery = RunDelivery.PENDING
    db.commit()

    with pytest.raises(DeliveryPendingError):
        await _submit(db, project, user, session)

    assert len(db.scalars(select(Run)).all()) == 1
    _assert_nothing_submitted(db, project)


def _assert_nothing_submitted(db: Session, project: Project) -> None:
    assert db.scalars(select(StudyRun)).all() == []
    assert not (project_dir(project) / "runs").exists()


async def test_a_cold_provisioned_workdir_is_restored_before_it_submits(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pixi: None
) -> None:
    user, project, session, _ = _study(db, tmp_path)
    _detach_workdir(db, project)
    for _ in hub_bucket(monkeypatch):
        _publish_and_clear(db, project)
        assert not has_workflow(project)

        submitted = await _submit(db, project, user, session)

        assert submitted.run.workflow == project.workflow_url
        assert (project_dir(project) / submitted.run.configfile).is_file()


async def test_a_local_study_on_a_lazily_restored_workdir_keeps_its_config(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pixi: None
) -> None:
    settings_override(mode="server", store={"lazy_min_bytes": 100})
    user, project, session, _ = _study(db, tmp_path)
    _detach_workdir(db, project)
    put_file(project, "big.nc", b"b" * 500)
    for _ in hub_bucket(monkeypatch):
        _publish_and_clear(db, project)
        hub.ensure_current(project.id)
        big = project_dir(project) / "big.nc"
        assert big.is_symlink()
        assert not big.exists()

        submitted = await _submit(db, project, user, session)
        # The worker's eager restore of a shared workdir.
        hub.ensure_current(project.id, eager=True)

        assert big.exists()
        assert (project_dir(project) / submitted.run.configfile).is_file()


async def test_submission_restore_keeps_an_unpublished_edit(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pixi: None
) -> None:
    settings_override(mode="server", store={"lazy_min_bytes": 100})
    user, project, session, _ = _study(db, tmp_path)
    _detach_workdir(db, project)
    put_file(project, "big.nc", b"b" * 500)
    for _ in hub_bucket(monkeypatch):
        _publish_and_clear(db, project)
        hub.ensure_current(project.id)
        # An editor's write that lands after the restore's hold check, before its
        # publish request.
        note = put_file(project, "notes.md", b"unpublished")

        await _submit(db, project, user, session)
        hub.ensure_current(project.id, eager=True)

        assert note.read_bytes() == b"unpublished"


async def test_a_viewer_is_refused(db: Session, tmp_path: Path) -> None:
    user, project, session, _ = _study(db, tmp_path)

    with pytest.raises(ForbiddenError):
        await _submit(
            db,
            project,
            user,
            session,
            access=editor_access(project, user, role=ProjectRole.VIEWER),
        )


async def test_a_registered_project_with_a_missing_directory_is_refused(
    db: Session, tmp_path: Path
) -> None:
    user, project, session, _ = _study(db, tmp_path)
    project.path = str(tmp_path / "gone")
    db.commit()

    with pytest.raises(ConflictError, match="project directory is unavailable"):
        await _submit(db, project, user, session)


@pytest.mark.parametrize(
    ("layout", "keep"),
    [("keep: [/resources/]\n", ["/resources/"]), (None, [])],
    ids=["layout-file", "no-layout-file"],
)
async def test_the_run_keeps_what_the_layout_file_declares(
    db: Session, tmp_path: Path, pixi: None, layout: str | None, keep: list[str]
) -> None:
    repo = local_git_repo(tmp_path)
    if layout:
        (repo / "workdir-layout.yaml").write_text(layout)
    user, project, session, _ = _study(db, tmp_path, repo=repo)

    submitted = await _submit(db, project, user, session)

    assert RENDERED_TARGET in [v.path for v in submitted.spec.verify]
    assert submitted.run.keep == keep


def _dispatch_params(
    project: Project, study: Study
) -> tuple[uuid.UUID, RunCreateParams]:
    run_id = uuid.uuid4()
    study_run = StudyRun(
        run_id=run_id,
        study_id=study.id,
        bundle=study.bundle,
        verify=[],
        submitted_at=utcnow(),
    )
    return run_id, RunCreateParams(
        workflow=project.path, run_id=run_id, study_run=study_run
    )


async def test_the_study_run_row_rides_the_runs_own_commit(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user, project, _, study = _study(db, tmp_path)
    access = editor_access(project, user)
    backend = add_backend(db)
    _, params = _dispatch_params(project, study)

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
    run_id, params = _dispatch_params(project, study)

    enqueue = queue.enqueue

    def boom(db_: Session, kind: str, *args: object, **kwargs: object) -> object:
        # The run commit enqueues a publish before the run's own transaction.
        if kind == "run":
            raise RuntimeError("enqueue failed")
        return enqueue(db_, kind, *args, **kwargs)

    monkeypatch.setattr(queue, "enqueue", boom)

    with pytest.raises(RuntimeError, match="enqueue failed"):
        await dispatch_run(
            db,
            access=editor_access(project, user),
            backend=add_backend(db),
            params=params,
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
    assert body.configfile == run_config_path(body.run_id)
    assert RENDERED_TARGET in body.targets
    assert body.ref == f':run{{id="{body.run_id}"}}'
    with new_session() as fresh:
        monitor = fresh.get(AgentMonitor, body.monitor_id)
        assert monitor is not None
        assert monitor.session_id == session.id
        assert monitor.subject_id == body.run_id
        assert monitor.name == "bundle-o1"
        assert monitor.state == MonitorState.ARMED
    assert open_study_of(db, session.id) is not None


@pytest.mark.parametrize(
    ("backends", "named", "lands_on"),
    [
        ([("remote", "slurm-ssh")], None, "remote"),
        ([("local", "local"), ("zecm", "slurm-ssh")], None, "local"),
        ([("local", "local"), ("zecm", "slurm-ssh")], "zecm", "zecm"),
    ],
    ids=["cluster-only", "beside-a-cluster", "naming-a-cluster"],
)
async def test_session_submit_lands_on_the_cluster_or_local_backend(
    db: Session,
    tmp_path: Path,
    pixi: None,
    backends: list[tuple[str, str]],
    named: str | None,
    lands_on: str,
) -> None:
    user, project, session, _ = _study(db, tmp_path)
    rows = {name: add_backend(db, name=name, kind=kind) for name, kind in backends}
    install_fake_backend(FakeComputeBackend())

    body = await submit_session_bundle(
        db,
        editor_access(project, user),
        session,
        backend=named,
        require_review=False,
    )

    assert db.get(Run, body.run_id).backend_id == rows[lands_on].id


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


@pytest.mark.parametrize(
    ("findings", "stale", "refusal"),
    [
        (None, False, "no review of this bundle: call bundle_review"),
        (
            [],
            True,
            "the review is of an earlier bundle or reference: call bundle_review again",
        ),
        (
            [_finding("blocking", "solver"), _finding("advisory")],
            False,
            "open blocking finding(s) on solver: resolve them and re-review",
        ),
        ([_finding("advisory")], False, None),
    ],
    ids=["no-review", "stale-review", "open-blocking-finding", "advisory-only"],
)
def test_a_review_refuses_a_submission_by_its_state(
    findings: list[dict[str, Any]] | None, *, stale: bool, refusal: str | None
) -> None:
    study = Study(bundle=bundle_doc())
    if findings is not None:
        _reviewed(study, *findings, stale=stale)

    assert review_refusal(study, None) == refusal


async def test_submit_with_exec_refuses_an_unusable_review(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, study = _study(db, tmp_path)
    _reviewed(study, _finding("blocking", "solver"), _finding("advisory"))
    db.commit()

    with pytest.raises(
        UnprocessableError, match=r"open blocking finding\(s\) on solver"
    ):
        await _submit(db, project, user, session, require_review=True)

    assert db.scalars(select(Run)).all() == []


async def test_a_current_review_submits_and_the_run_carries_it(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, study = _study(db, tmp_path)
    _reviewed(study, _finding("advisory"))
    db.commit()

    submitted = await _submit(db, project, user, session, require_review=True)

    row = db.get(StudyRun, submitted.run.id)
    assert row is not None
    assert row.review == study.review


async def test_a_review_goes_stale_with_the_references_config(
    db: Session,
    tmp_path: Path,
    pixi: None,
    katalog: FakeKatalog,  # noqa: F811
    private_bucket: None,  # noqa: F811
) -> None:
    publish_reference(katalog, tmp_path / "katalog")
    user, project, session, study = _study(db, tmp_path, bundle_doc(reference="base"))
    attach.attach_run(db, editor_access(project, user), "base")
    _reviewed(study)
    study.review_bundle_hash = reviewed_hash(study, project)
    db.commit()
    assert study_view(db, session).review_current
    entry = project_dir(project) / "katalog" / "base" / "entry.yaml"
    text = entry.read_text()
    entry.unlink()
    entry.write_text(text.replace("foresight: myopic", "foresight: overnight"))

    assert not study_view(db, session).review_current
    backend = add_backend(db).name
    with pytest.raises(UnprocessableError, match="earlier bundle or reference"):
        await _submit(db, project, user, session, backend=backend, require_review=True)

    entry.write_text(text)
    submitted = await _submit(
        db, project, user, session, backend=backend, require_review=True
    )
    assert submitted.ordinal == 1


def _unfilled_study(db: Session, user: User, project: Project) -> Study:
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    study = settle_all(db, study_for(db, session), GOOD_SPECS)
    study.bundle = bundle_doc()
    db.commit()
    return study


def test_the_study_gate_fills_an_unfilled_project(
    unfilled_env,
) -> None:
    db, user, project = unfilled_env
    study = _unfilled_study(db, user, project)

    gate(db, study, project)

    db.refresh(project)
    assert project.source_state == "filled"
    assert (project_dir(project) / "config" / "config.yaml").exists()


def test_the_study_gate_leaves_a_draft_without_a_bundle_unfilled(
    unfilled_env,
) -> None:
    db, user, project = unfilled_env
    study = _unfilled_study(db, user, project)
    study.bundle = None
    db.commit()

    gate(db, study, project)

    db.refresh(project)
    assert project.source_state == "unfilled"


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
        await _submit(db, project, user, session)

    assert db.scalars(select(Run)).all() == []
