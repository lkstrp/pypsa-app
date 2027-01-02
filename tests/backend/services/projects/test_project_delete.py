"""Deleting a project leaves no orphan row and flags the live turn.

Runs over `engine_db`, so the cascade is the database's own on both engines.
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import delete as sql_delete
from sqlalchemy import event, func, select

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import (
    AgentMessage,
    AgentMonitor,
    AgentRun,
    AgentSession,
    ComputeBackendRow,
    Document,
    Job,
    LedgerEntry,
    MessageStatus,
    NetworkSourceVerdict,
    Project,
    ProjectMember,
    ProjectRole,
    Run,
    RunJob,
    RunJobStatus,
    RunStatus,
    SourceOrigin,
    Study,
    StudyRun,
    VerdictKind,
)
from pypsa_app.backend.models.base import utcnow
from pypsa_app.backend.services.projects import delete
from pypsa_app.backend.services.projects.project import create_project
from pypsa_app.backend.services.runs import console
from pypsa_app.backend.workdir.paths import project_dir
from tests.support.fakes.compute import (
    FakeComputeBackend,
    install_fake_backend,
    usage_answer,
)
from tests.support.git import git, history_ref_of
from tests.support.settings import settings_override
from tests.support.study import local_git_repo, registered_project
from tests.support.users import add_user, editor_access

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from sqlalchemy.engine import Result
    from sqlalchemy.orm import ORMExecuteState, Session


def _count(db: Session, model: type, column, value: uuid.UUID) -> int:
    return (
        db.scalar(select(func.count()).select_from(model).where(column == value)) or 0
    )


async def test_delete_leaves_no_orphan_and_flags_the_live_turn(
    engine_db: Session, tmp_path: Path
) -> None:
    db = engine_db
    settings_override(mode="server", app={"projects_root": str(tmp_path / "p")})
    owner = add_user(db)
    project = create_project(db, owner, "doomed")
    pid = project.id
    root = project_dir(project)
    assert root.is_dir()

    run = Run(id=uuid.uuid4(), project_id=pid, workflow="wf")
    db.add(run)
    db.flush()
    db.add(
        RunJob(run_id=run.id, snakemake_job_id=1, rule="r", status=RunJobStatus.QUEUED)
    )
    report = Document(project_id=pid, kind="report", name="rep", slug="rep")
    db.add(report)
    db.flush()
    session = AgentSession(user_id=owner.id, project_id=pid)
    # A partial unique index allows one open message per session.
    second_session = AgentSession(user_id=owner.id, project_id=pid)
    db.add_all([session, second_session])
    db.flush()
    streaming = AgentMessage(
        session_id=session.id, role="assistant", status=MessageStatus.STREAMING
    )
    queued = AgentMessage(
        session_id=second_session.id, role="user", status=MessageStatus.QUEUED
    )
    db.add_all([streaming, queued])
    db.flush()
    monitor = AgentMonitor(
        session_id=session.id,
        subject_id=run.id,
        name="m",
        message="watch",
    )
    agent_run = AgentRun(
        session_id=session.id,
        message_id=streaming.id,
        agent="a",
        input={},
        status="running",
        started_at=utcnow(),
    )
    study = Study(project_id=pid, session_id=session.id)
    db.add_all([monitor, agent_run, study])
    db.flush()
    study_run = StudyRun(
        run_id=run.id, study_id=study.id, bundle={}, verify=[], submitted_at=utcnow()
    )
    verdict = NetworkSourceVerdict(
        project_id=pid,
        path="a.nc",
        size=1,
        mtime_ns=1,
        kind=VerdictKind.FAILED,
        origin=SourceOrigin.UPLOAD,
    )
    held_job = queue.enqueue(db, "turn", streaming.id, group_key=None)
    held_job.claimed_by = uuid.uuid4()
    held_job.lease_until = utcnow() + dt.timedelta(hours=1)
    unheld_job = queue.enqueue(db, "turn", queued.id, group_key=None)
    db.add_all([study_run, verdict])
    db.commit()
    held_id, unheld_id = held_job.id, unheld_job.id
    child_ids = {
        Run: run.id,
        Document: report.id,
        AgentSession: session.id,
        AgentMonitor: monitor.id,
        AgentRun: agent_run.id,
        Study: study.id,
    }
    run_id = run.id
    message_ids = [streaming.id, queued.id]
    session_ids = [session.id, second_session.id]

    result = await delete.delete_project(
        db,
        editor_access(project, owner, ProjectRole.OWNER),
    )
    db.expire_all()

    assert result.message == "Project deleted"
    assert _count(db, Project, Project.id, pid) == 0
    assert _count(db, ProjectMember, ProjectMember.project_id, pid) == 0
    assert _count(db, Run, Run.project_id, pid) == 0
    assert _count(db, Document, Document.project_id, pid) == 0
    assert _count(db, AgentSession, AgentSession.project_id, pid) == 0
    assert _count(db, Study, Study.project_id, pid) == 0
    assert _count(db, NetworkSourceVerdict, NetworkSourceVerdict.project_id, pid) == 0
    for model, child_id in child_ids.items():
        assert _count(db, model, model.id, child_id) == 0, model.__name__
    assert _count(db, RunJob, RunJob.run_id, run_id) == 0
    assert _count(db, StudyRun, StudyRun.run_id, run_id) == 0
    for message_id in message_ids:
        assert _count(db, AgentMessage, AgentMessage.id, message_id) == 0
    for session_id in session_ids:
        assert _count(db, AgentSession, AgentSession.id, session_id) == 0
        assert _count(db, AgentMessage, AgentMessage.session_id, session_id) == 0
        assert _count(db, AgentMonitor, AgentMonitor.session_id, session_id) == 0
        assert _count(db, AgentRun, AgentRun.session_id, session_id) == 0

    held = db.get(Job, held_id)
    assert held is not None
    assert held.cancel_requested is True
    assert held.done_at is None
    unheld = db.get(Job, unheld_id)
    assert unheld is not None
    assert unheld.done_at is not None
    assert not root.exists()


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
@pytest.mark.parametrize("locked", [False, True], ids=["free", "locked"])
async def test_deleting_a_registered_project_drops_its_refs_alone(
    engine_db: Session, tmp_path: Path, *, locked: bool
) -> None:
    db = engine_db
    owner = add_user(db)
    repo = local_git_repo(tmp_path)
    project = registered_project(db, owner, repo)
    own = history_ref_of(project.id)
    kept = [history_ref_of(uuid.uuid4()), "refs/heads/main"]
    for ref in (own, own.removesuffix("history") + "head", kept[0]):
        git("update-ref", ref, "HEAD", cwd=repo)
    if locked:
        (repo / ".git" / f"{own}.lock").touch()

    await delete.delete_project(db, editor_access(project, owner, ProjectRole.OWNER))

    assert db.scalars(select(Project)).all() == []
    refs = git("for-each-ref", "--format=%(refname)", cwd=repo).split()
    assert set(kept) <= set(refs)
    assert (own in refs) is locked


def _project_with_runs(
    db: Session,
    tmp_path: Path,
    statuses: tuple[RunStatus, ...] = (RunStatus.RUNNING, RunStatus.COMPLETED),
) -> tuple[Project, list[uuid.UUID]]:
    """A project with one run per status, each owing a sample."""
    settings_override(mode="server", app={"projects_root": str(tmp_path / "p")})
    owner = add_user(db)
    project = create_project(db, owner, "metered")
    backend = ComputeBackendRow(name="slurm", type="slurm-ssh")
    db.add(backend)
    db.flush()
    run_ids = []
    for status in statuses:
        kind = "run" if status == RunStatus.RUNNING else "meter"
        run = Run(
            id=uuid.uuid4(),
            project_id=project.id,
            backend_id=backend.id,
            user_id=owner.id,
            workflow="wf",
            status=status,
        )
        db.add(run)
        queue.enqueue(db, kind, run.id, group_key=f"run:{run.id}")
        run_ids.append(run.id)
    db.commit()
    for run_id in run_ids:
        console.append(run_id, "started\n")
    return project, run_ids


async def _delete(db: Session, project: Project) -> None:
    access = editor_access(project, role=ProjectRole.OWNER)
    await delete.delete_project(db, access)
    db.expire_all()


def _ledger(db: Session) -> dict[str, tuple[float, uuid.UUID | None]]:
    return {
        row.source_id: (float(row.quantity), row.project_id)
        for row in db.scalars(select(LedgerEntry))
    }


async def test_delete_bills_the_runs_that_still_owe_a_sample(
    engine_db: Session, tmp_path: Path
) -> None:
    db = engine_db
    install_fake_backend(FakeComputeBackend(usage_samples=[usage_answer(30)]))
    project, run_ids = _project_with_runs(db, tmp_path)
    pid = project.id

    await _delete(db, project)

    assert _ledger(db) == {str(run_id): (30, None) for run_id in run_ids}
    assert _count(db, Project, Project.id, pid) == 0


@pytest.mark.parametrize("during", ["sampling", "release"])
async def test_a_run_launched_during_the_delete_is_billed_too(
    engine_db: Session, tmp_path: Path, during: str
) -> None:
    db = engine_db

    class _HookedDelete(FakeComputeBackend):
        async def delete(self, job_id: str, workdir: str) -> None:
            await super().delete(job_id, workdir)
            if during == "release" and len(self.deleted) == 1:
                launch()

    fake = install_fake_backend(_HookedDelete(usage_samples=[usage_answer(30)]))
    project, run_ids = _project_with_runs(db, tmp_path, (RunStatus.RUNNING,))
    first = db.get(Run, run_ids[0])
    assert first is not None
    late = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        backend_id=first.backend_id,
        user_id=first.user_id,
        workflow="wf",
        status=RunStatus.RUNNING,
    )
    late_id = late.id
    db.commit()

    def launch() -> None:
        with new_session() as other:
            other.add(late)
            queue.enqueue(other, "run", late_id, group_key=f"run:{late_id}")
            other.commit()

    def launch_once(_final: bool) -> None:  # noqa: FBT001 the hook is positional
        fake.on_usage = None
        launch()

    if during == "sampling":
        fake.on_usage = launch_once

    await _delete(db, project)

    assert _ledger(db) == {str(run_id): (30, None) for run_id in (*run_ids, late_id)}
    assert sorted(fake.deleted) == sorted(map(str, (*run_ids, late_id)))


def _after_the_last_run_list(
    db: Session, fake: FakeComputeBackend, runs: int, action: Callable[[], None]
) -> None:
    """Run ``action`` once, after the run list that finds every run released."""
    pending = [action]

    def hooked(state: ORMExecuteState) -> Result | None:
        listed = state.is_select and [
            (column["entity"], column["name"])
            for column in state.statement.column_descriptions
        ]
        if not (pending and listed == [(Run, "id")] and len(fake.deleted) == runs):
            return None
        rows = state.invoke_statement().freeze()
        pending.pop()()
        return rows()

    event.listen(db, "do_orm_execute", hooked)


async def test_a_run_inserted_just_before_the_drop_is_billed_too(
    engine_db: Session, tmp_path: Path
) -> None:
    db = engine_db
    fake = install_fake_backend(FakeComputeBackend(usage_samples=[usage_answer(30)]))
    project, run_ids = _project_with_runs(db, tmp_path, (RunStatus.COMPLETED,))
    pid = project.id
    first = db.get(Run, run_ids[0])
    assert first is not None
    late_id = uuid.uuid4()
    late = Run(
        id=late_id,
        project_id=pid,
        backend_id=first.backend_id,
        user_id=first.user_id,
        workflow="wf",
        status=RunStatus.RUNNING,
    )
    db.commit()

    def launch() -> None:
        with new_session() as other:
            other.add(late)
            queue.enqueue(other, "run", late_id, group_key=f"run:{late_id}")
            other.commit()

    _after_the_last_run_list(db, fake, 1, launch)

    await _delete(db, project)

    assert _ledger(db) == {str(run_id): (30, None) for run_id in (*run_ids, late_id)}
    assert sorted(fake.deleted) == sorted(map(str, (*run_ids, late_id)))
    assert _count(db, Project, Project.id, pid) == 0


async def test_a_delete_that_lost_to_another_removes_nothing(
    engine_db: Session, tmp_path: Path
) -> None:
    db = engine_db
    fake = install_fake_backend(FakeComputeBackend(usage_samples=[usage_answer(30)]))
    project, _ = _project_with_runs(db, tmp_path)
    pid = project.id
    root = project_dir(project)

    def other_delete() -> None:
        with new_session() as other:
            other.execute(sql_delete(Project).where(Project.id == pid))
            other.commit()

    _after_the_last_run_list(db, fake, 2, other_delete)

    result = await delete.delete_project(
        db, editor_access(project, role=ProjectRole.OWNER)
    )

    assert result.message == "Project deleted"
    assert root.is_dir()


@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
async def test_a_folder_moved_during_the_releases_is_the_one_cleaned(
    engine_db: Session, tmp_path: Path
) -> None:
    db = engine_db
    repo = local_git_repo(tmp_path)
    project = registered_project(db, add_user(db), repo)
    moved = tmp_path / "moved"
    for folder in (repo, moved):
        (folder / ".pypsa-app").mkdir(parents=True, exist_ok=True)

    def move() -> None:
        with new_session() as other:
            other.get_one(Project, project_id).path = str(moved)
            other.commit()

    project_id = project.id
    _after_the_last_run_list(db, FakeComputeBackend(), 0, move)

    await _delete(db, project)

    assert (repo / ".pypsa-app").is_dir()
    assert not (moved / ".pypsa-app").exists()


async def test_a_failing_sample_refuses_the_delete_and_removes_nothing(
    engine_db: Session, tmp_path: Path
) -> None:
    db = engine_db
    fake = install_fake_backend(
        FakeComputeBackend(usage_samples=[usage_answer(30), RuntimeError("sacct down")])
    )
    project, run_ids = _project_with_runs(db, tmp_path)
    pid = project.id
    root = project_dir(project)

    with pytest.raises(UnavailableError, match="final usage could not be recorded"):
        await _delete(db, project)
    db.expire_all()

    assert _count(db, Project, Project.id, pid) == 1
    assert root.is_dir()
    for run_id, status in zip(
        run_ids, (RunStatus.CANCELLED, RunStatus.COMPLETED), strict=True
    ):
        run = db.get(Run, run_id)
        assert run is not None
        assert run.status == status
        assert console.local_path(run_id).exists()
    assert fake.deleted == []


@pytest.mark.parametrize(
    "samples",
    [
        [RuntimeError("sacct down")],
        [RuntimeError("sacct down"), usage_answer(30)],
    ],
    ids=["every-sample-fails", "one-sample-fails"],
)
async def test_a_refused_delete_still_cancels_every_live_run(
    engine_db: Session, tmp_path: Path, samples: list
) -> None:
    db = engine_db
    fake = install_fake_backend(FakeComputeBackend(usage_samples=samples))
    project, run_ids = _project_with_runs(db, tmp_path, (RunStatus.RUNNING,) * 3)
    pid = project.id

    with pytest.raises(UnavailableError) as refusal:
        await _delete(db, project)
    db.expire_all()

    assert refusal.value.status_code == 503
    assert _count(db, Project, Project.id, pid) == 1
    for run_id in run_ids:
        run = db.get(Run, run_id)
        assert run is not None
        assert run.status == RunStatus.CANCELLED
        assert console.local_path(run_id).exists()
    assert len(fake.usage_calls) == 3
    assert fake.deleted == []


async def test_a_backend_that_cannot_remove_a_job_does_not_block_the_delete(
    engine_db: Session, tmp_path: Path
) -> None:
    db = engine_db
    install_fake_backend(
        FakeComputeBackend(
            usage_samples=[usage_answer(30)], delete_error=RuntimeError("backend down")
        )
    )
    project, _ = _project_with_runs(db, tmp_path)
    pid = project.id

    await _delete(db, project)

    assert _count(db, Project, Project.id, pid) == 0
