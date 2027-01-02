"""The run row records the user who dispatched it."""

from __future__ import annotations

import asyncio
import hashlib
import os
import subprocess
import sys
from typing import TYPE_CHECKING

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import select

from pypsa_app.backend.api.routes.runs import router as runs_router
from pypsa_app.backend.errors import (
    ConflictError,
    DeliveryPendingError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import (
    AgentMessage,
    MessageStatus,
    Run,
    RunDelivery,
    RunInput,
    Study,
)
from pypsa_app.backend.services.assistant.session_log import MemorySessionLog
from pypsa_app.backend.services.assistant.turn_changes import TurnChanges
from pypsa_app.backend.services.assistant.turn_sink import TurnSink
from pypsa_app.backend.services.projects import fork
from pypsa_app.backend.services.projects.history import commit_pending
from pypsa_app.backend.services.projects.workdir import write_workdir_file
from pypsa_app.backend.services.runs import queries
from pypsa_app.backend.services.runs.config_deviations import run_config_deviations
from pypsa_app.backend.services.runs.dispatch import (
    RunCreateParams,
    dispatch_run,
    resolve_run_target,
)
from pypsa_app.backend.workdir import history
from pypsa_app.backend.workdir.git import ProjectFileError
from pypsa_app.backend.workdir.paths import (
    NO_GIT_DETAIL,
    create_session_dir,
    exclude_app_dir,
    project_dir,
    write_project_identity,
)
from pypsa_app.backend.workdir.uploads import (
    finish_staged_upload,
    partial_upload_path,
    stage_upload,
)
from runner._models import HealthResponse
from tests.support.agent import handover_line
from tests.support.agent_monitors import add_run, add_session
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend
from tests.support.git import (
    block_app_ref,
    checkout_state,
    git,
    history_ref_of,
)
from tests.support.settings import EXEC_HOST_SETTINGS, settings_override
from tests.support.study import add_backend, local_git_repo, registered_project
from tests.support.template import downloads_fail
from tests.support.turns import add_prompt, add_reply, own_paths
from tests.support.users import add_user, admin_user, editor_access
from tests.support.yaml_bombs import YAML_BOMBS

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import APIRouter, FastAPI
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, User


async def test_a_dispatched_run_carries_the_acting_user(
    db: Session, tmp_path: Path
) -> None:
    user = add_user(db)
    project = registered_project(db, user, local_git_repo(tmp_path))

    run = await dispatch_run(
        db,
        access=editor_access(project, user),
        backend=add_backend(db),
        params=RunCreateParams(workflow=project.path),
    )

    assert db.get(Run, run.id).user_id == user.id


async def test_a_dispatch_fills_an_unfilled_project(unfilled_env) -> None:
    settings_override(**EXEC_HOST_SETTINGS)
    db, user, project = unfilled_env
    backend = add_backend(db)
    access = editor_access(project, user)

    resolved, workflow = resolve_run_target(
        db, access=access, backend_name=backend.name
    )
    run = await dispatch_run(
        db,
        access=access,
        backend=resolved,
        params=RunCreateParams(workflow=workflow),
    )

    db.refresh(project)
    assert project.source_state == "filled"
    assert db.get(Run, run.id).project_id == project.id
    assert (project_dir(project) / "Snakefile").exists()


async def test_a_failing_fill_stops_the_dispatch(
    unfilled_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, user, project = unfilled_env
    backend = add_backend(db)

    with (
        downloads_fail(monkeypatch),
        pytest.raises(UnavailableError, match="could not be prepared"),
    ):
        await dispatch_run(
            db,
            access=editor_access(project, user),
            backend=backend,
            params=RunCreateParams(workflow=project.workflow_url),
        )

    db.refresh(project)
    assert project.source_state == "unfilled"


def _registered(db: Session, tmp_path: Path) -> tuple[User, Project, Path]:
    user = add_user(db)
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo)
    return user, project, repo


async def _dispatch(db: Session, user: User, project: Project, **params) -> Run:
    return await dispatch_run(
        db,
        access=editor_access(project, user),
        backend=add_backend(db),
        params=RunCreateParams(workflow=project.path, **params),
    )


async def test_a_leftover_snapshot_marker_does_not_stop_a_local_run(
    db: Session, tmp_path: Path
) -> None:
    user, project, repo = _registered(db, tmp_path)
    project.model_id = "pypsa-eur"
    db.commit()
    marker = repo / ".pypsa-app" / "state" / "snapshot.json"
    marker.parent.mkdir(parents=True)
    marker.write_text('{"version": 3}')

    run = await _dispatch(db, user, project)

    assert db.get(Run, run.id).project_id == project.id


async def test_a_dispatch_commits_pending_changes_and_runs_that_commit(
    db: Session, tmp_path: Path
) -> None:
    user, project, repo = _registered(db, tmp_path)
    (repo / "Snakefile").write_text("rule changed:\n")
    before = checkout_state(repo)

    run = await _dispatch(db, user, project)

    recorded = git("rev-parse", history_ref_of(project.id), cwd=repo)
    assert run.git_sha == recorded
    assert recorded != git("rev-parse", "HEAD", cwd=repo)
    assert git("show", f"{recorded}:Snakefile", cwd=repo) == "rule changed:"
    assert checkout_state(repo) == before


async def test_an_uncommitted_edit_of_the_default_config_is_a_deviation(
    db: Session, tmp_path: Path
) -> None:
    user, project, repo = _registered(db, tmp_path)
    default = repo / "config" / "config.default.yaml"
    head = git("rev-parse", "HEAD", cwd=repo)
    default.write_text(default.read_text().replace("name: gurobi", "name: highs"))

    run = await _dispatch(db, user, project, configfile="config/config.default.yaml")
    git("commit", "-am", "move on", cwd=repo)
    found = run_config_deviations(run)

    assert found.base_sha == head
    assert [d.path for d in found.deviations] == ["solving.solver.name"]


def _show(repo: Path, spec: str) -> bytes:
    return subprocess.run(
        ["git", "show", spec], cwd=repo, check=True, capture_output=True
    ).stdout


def _record(repo: Path, run: Run) -> dict:
    return yaml.safe_load(_show(repo, f"{run.git_sha}:runs/{run.id}/record.yaml"))


def _committed(repo: Path, sha: str) -> list[str]:
    return git(
        "diff-tree", "-r", "--name-only", "--no-commit-id", sha, cwd=repo
    ).split()


async def test_a_run_commits_its_config_and_record(db: Session, tmp_path: Path) -> None:
    user, project, repo = _registered(db, tmp_path)
    (repo / "Snakefile").write_text("rule changed:\n")
    (repo / ".gitignore").write_text("data/\n")
    (repo / "data").mkdir()
    (repo / "data" / "extra.csv").write_bytes(b"a,b\n")
    config = b"run:\r\n  name: \xc3\xa9t\xc3\xa9\r\n"
    (repo / "config" / "mine.yaml").write_bytes(config)
    before = checkout_state(repo)

    run = await _dispatch(
        db,
        user,
        project,
        configfile="config/mine.yaml",
        snakemake_args=["all", "--forceall", "--", "plot it"],
    )

    folder = f"runs/{run.id}"
    log = git("log", "-1", "--format=%an|%s|%b", run.git_sha, cwd=repo)
    assert log.split("|") == [
        user.username,
        "Run config/mine.yaml",
        f"Run: {run.id}",
    ]
    assert _committed(repo, run.git_sha) == [
        f"{folder}/config.yaml",
        f"{folder}/record.yaml",
    ]
    assert "Snakefile" in _committed(repo, f"{run.git_sha}^")
    assert _show(repo, f"{run.git_sha}:{folder}/config.yaml") == config
    assert run.config_snapshot == config.decode()
    assert run.configfile == "config/mine.yaml"

    digest = hashlib.sha256(b"a,b\n").hexdigest()
    record = _record(repo, run)
    assert record == {
        "id": str(run.id),
        "name": "config/mine.yaml",
        "command": (
            f"snakemake all --configfile {folder}/config.yaml --forceall -- 'plot it'"
        ),
        "targets": ["all", "plot it"],
        "snakemake_args": ["all", "--forceall", "--", "plot it"],
        "config_source": "config/mine.yaml",
        "image": None,
        "inputs": [{"path": "data/extra.csv", "size": 4, "sha256": digest}],
    }
    rows = db.scalars(select(RunInput).where(RunInput.run_id == run.id)).all()
    assert [(r.path, r.size, r.hash, r.reason) for r in rows] == [
        ("data/extra.csv", 4, digest, None)
    ]
    assert checkout_state(repo) == before


async def test_a_clean_projects_run_is_one_commit_on_the_pin(
    db: Session, tmp_path: Path
) -> None:
    user, project, repo = _registered(db, tmp_path)

    run = await _dispatch(db, user, project)

    assert git("rev-parse", f"{run.git_sha}^", cwd=repo) == git(
        "rev-parse", "HEAD", cwd=repo
    )
    assert _committed(repo, run.git_sha) == [f"runs/{run.id}/record.yaml"]
    record = _record(repo, run)
    assert record["command"] == "snakemake"
    assert record["config_source"] is None
    assert record["inputs"] == []
    assert run.config_snapshot is None


async def test_a_run_leaves_git_status_as_it_was(db: Session, tmp_path: Path) -> None:
    user, project, repo = _registered(db, tmp_path)
    exclude_app_dir(repo)
    (repo / "runs").mkdir()
    (repo / "runs" / "own.txt").write_text("the user's\n")
    before = git("status", "--porcelain", "-uall", cwd=repo)

    run = await _dispatch(db, user, project)

    assert git("status", "--porcelain", "-uall", cwd=repo) == before
    assert _committed(repo, run.git_sha) == [f"runs/{run.id}/record.yaml"]


async def test_a_missing_config_file_refuses_and_leaves_nothing(
    db: Session, tmp_path: Path
) -> None:
    user, project, repo = _registered(db, tmp_path)

    with pytest.raises(UnprocessableError, match=r"config/gone\.yaml"):
        await _dispatch(db, user, project, configfile="config/gone.yaml")

    assert db.query(Run).count() == 0
    assert not (repo / "runs").exists()
    assert history.tip(project) == git("rev-parse", "HEAD", cwd=repo)


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((runs_router, "/runs"),)


def _post_run(app: FastAPI, db: Session, project: Project, configfile: str):
    add_backend(db)
    body = {"project_id": str(project.id), "configfile": configfile}
    return TestClient(app).post(
        "/runs/", headers={"Accept": "application/json"}, json=body
    )


@pytest.mark.parametrize(
    "text",
    [*YAML_BOMBS.values(), "a: 1\n" + "#" * 1024 * 1024],
    ids=[*YAML_BOMBS, "over-1-mib"],
)
def test_a_config_over_budget_refuses_the_run(
    app: FastAPI, db: Session, tmp_path: Path, text: str
) -> None:
    repo = local_git_repo(tmp_path)
    project = registered_project(db, admin_user(db), repo)
    (repo / "config" / "bomb.yaml").write_text(text)

    res = _post_run(app, db, project, "config/bomb.yaml")

    assert res.status_code == 422, res.text
    detail = res.json()["detail"]
    assert detail.startswith("The config file config/bomb.yaml is too large to load")
    assert db.query(Run).count() == 0


def test_a_config_with_a_syntax_error_is_still_accepted(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    repo = local_git_repo(tmp_path)
    project = registered_project(db, admin_user(db), repo)
    (repo / "config" / "broken.yaml").write_text("a: [1, 2\n")

    res = _post_run(app, db, project, "config/broken.yaml")

    assert res.status_code == 201, res.text


def test_a_created_run_derives_its_folder_off_the_event_loop(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    repo = local_git_repo(tmp_path)
    project = registered_project(db, admin_user(db), repo)
    on_loop: list[bool] = []

    def record(*_: object) -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            on_loop.append(False)
        else:
            on_loop.append(True)

    # Watches every thread's calls without replacing the function.
    monitoring = sys.monitoring
    tool, event = monitoring.PROFILER_ID, monitoring.events.PY_START
    monitoring.use_tool_id(tool, "on-loop")
    try:
        monitoring.register_callback(tool, event, record)
        monitoring.set_local_events(tool, queries.run_folder_of.__code__, event)
        res = _post_run(app, db, project, "config/config.default.yaml")
    finally:
        monitoring.set_local_events(tool, queries.run_folder_of.__code__, 0)
        monitoring.register_callback(tool, event, None)
        monitoring.free_tool_id(tool)

    assert res.status_code == 201, res.text
    assert on_loop == [False]


async def test_a_linked_runs_folder_is_refused_and_nothing_is_written_through_it(
    db: Session, tmp_path: Path
) -> None:
    user, project, repo = _registered(db, tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (repo / "runs").symlink_to(outside)

    with pytest.raises(ProjectFileError, match="runs"):
        await _dispatch(db, user, project)

    assert list(outside.iterdir()) == []
    assert db.query(Run).count() == 0


async def test_an_ignored_runs_folder_still_dispatches(
    db: Session, tmp_path: Path
) -> None:
    user, project, repo = _registered(db, tmp_path)
    (repo / ".gitignore").write_text("runs/\n")

    run = await _dispatch(db, user, project)

    assert run.git_sha == history.tip(project)
    assert git("ls-tree", "-r", "--name-only", run.git_sha, "runs", cwd=repo) == ""
    assert (repo / "runs" / str(run.id) / "record.yaml").is_file()


async def test_a_rule_naming_the_config_leaves_the_run_folder_whole(
    db: Session, tmp_path: Path
) -> None:
    user, project, repo = _registered(db, tmp_path)
    (repo / ".gitignore").write_text("config.yaml\nrecord.yaml\n")
    (repo / "config" / "mine.yaml").write_text("a: 1\n")

    run = await _dispatch(db, user, project, configfile="config/mine.yaml")

    assert _committed(repo, run.git_sha) == [
        f"runs/{run.id}/config.yaml",
        f"runs/{run.id}/record.yaml",
    ]


async def test_a_failing_run_commit_removes_the_run_folder(
    db: Session, tmp_path: Path
) -> None:
    user, project, repo = _registered(db, tmp_path)
    block_app_ref(repo, project.id)

    with pytest.raises(UnavailableError, match="could not be committed"):
        await _dispatch(db, user, project)

    assert db.query(Run).count() == 0
    assert list((repo / "runs").iterdir()) == []


async def test_a_run_left_unpublished_meanwhile_refuses_before_the_run_commit(
    db: Session, tmp_path: Path
) -> None:
    user, project, repo = _registered(db, tmp_path)

    class _EndsARunUnpublished(FakeComputeBackend):
        async def health(self) -> HealthResponse:
            add_run(db, project=project).delivery = RunDelivery.PENDING
            db.commit()
            return await super().health()

    settings_override(mode="server", runs={"exec_runtime": "microvm"})
    install_fake_backend(_EndsARunUnpublished([]))

    with pytest.raises(DeliveryPendingError):
        await _dispatch(db, user, project)

    assert not (repo / "runs").exists()
    assert history.tip(project) == git("rev-parse", "HEAD", cwd=repo)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")
async def test_unreadable_data_refuses_the_dispatch_by_name(
    db: Session, tmp_path: Path
) -> None:
    user, project, repo = _registered(db, tmp_path)
    (repo / ".gitignore").write_text("data/\n")
    (repo / "data").mkdir()
    (repo / "data" / "locked.csv").write_text("a\n")
    (repo / "data" / "locked.csv").chmod(0)

    with pytest.raises(ProjectFileError, match=r"'data/locked\.csv'"):
        await _dispatch(db, user, project)

    assert db.query(Run).count() == 0


class _FailingHost(FakeComputeBackend):
    async def health(self) -> HealthResponse:
        msg = "exec host gone"
        raise ConnectionError(msg)


@pytest.mark.parametrize(
    ("backend", "expected"),
    [
        (
            FakeComputeBackend(
                [],
                health_response=HealthResponse(
                    status="ok",
                    transport=True,
                    runtime="microvm",
                    image_digest="sha256:abc",
                ),
            ),
            "sha256:abc",
        ),
        (
            FakeComputeBackend(
                [],
                health_response=HealthResponse(
                    status="degraded", transport=False, runtime="microvm"
                ),
            ),
            None,
        ),
        (_FailingHost([]), None),
    ],
    ids=["reachable", "unreachable", "failing"],
)
async def test_the_record_names_the_guest_image_the_exec_host_reports(
    db: Session,
    tmp_path: Path,
    backend: FakeComputeBackend,
    expected: str | None,
) -> None:
    user, project, repo = _registered(db, tmp_path)
    settings_override(mode="server", runs={"exec_runtime": "microvm"})
    install_fake_backend(backend)

    run = await _dispatch(db, user, project)

    assert _record(repo, run)["image"] == expected
    assert backend.stop_calls == 1


def _streaming_reply(
    db: Session, user: User, project: Project, changes: TurnChanges
) -> AgentMessage:
    prompt = add_prompt(db, add_session(db, user, project))
    return add_reply(db, prompt, changes, status=MessageStatus.STREAMING)


async def test_a_turns_dispatch_and_its_end_each_commit_as_the_turn(
    db: Session, tmp_path: Path
) -> None:
    user, project, repo = _registered(db, tmp_path)
    reply = _streaming_reply(db, user, project, own_paths("Snakefile"))
    (repo / "Snakefile").write_text("rule first:\n")

    run = await _dispatch(db, user, project, agent_session_id=reply.session_id)
    (repo / "Snakefile").write_text("rule second:\n")
    db.refresh(reply)
    reply.turn_changes = own_paths("Snakefile").to_record()
    db.commit()
    commit_pending(project.id, user_id=user.id, turn_id=reply.id)

    db.refresh(project)
    first, second = history.turn_commits(project, [reply.id])
    assert git("rev-parse", f"{run.git_sha}^", cwd=repo) == first
    diff = history.turn_diff(project, [reply.id])
    assert (diff.parent, diff.commit) == (git("rev-parse", "HEAD", cwd=repo), second)


async def test_a_users_own_edit_is_not_the_dispatching_turns(
    db: Session, tmp_path: Path
) -> None:
    user, project, repo = _registered(db, tmp_path)
    reply = _streaming_reply(db, user, project, own_paths("Snakefile"))
    (repo / "Snakefile").write_text("rule agent:\n")
    # The user saves a file while the agent is thinking.
    (repo / "notes.md").write_text("user edit\n")

    run = await _dispatch(db, user, project, agent_session_id=reply.session_id)

    db.refresh(project)
    diff = history.turn_diff(project, [reply.id])
    assert [f.path for f in diff.files] == ["Snakefile"]
    log = git("log", "-1", "--format=%an|%s", f"{run.git_sha}^", cwd=repo)
    assert log == f"{user.username}|Changes made outside the app"


async def test_a_dispatch_commits_beside_rows_its_session_has_not_committed(
    db: Session, tmp_path: Path
) -> None:
    """A study submit hands over a session holding its freshly flushed study."""
    user, project, repo = _registered(db, tmp_path)
    reply = _streaming_reply(db, user, project, TurnChanges())
    (repo / "Snakefile").write_text("rule changed:\n")
    backend = add_backend(db)
    db.add(Study(project_id=project.id, session_id=reply.session_id))
    db.flush()

    run = await dispatch_run(
        db,
        access=editor_access(project, user),
        backend=backend,
        params=RunCreateParams(workflow=project.path),
    )

    assert run.git_sha != git("rev-parse", "HEAD", cwd=repo)


async def test_a_failing_commit_refuses_the_dispatch(
    db: Session, tmp_path: Path
) -> None:
    user, project, repo = _registered(db, tmp_path)
    (repo / "Snakefile").write_text("rule changed:\n")
    block_app_ref(repo, project.id)

    with pytest.raises(UnavailableError, match="could not be committed"):
        await _dispatch(db, user, project)

    assert db.query(Run).count() == 0


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")
async def test_a_file_the_app_may_not_read_is_named_to_the_user(
    db: Session, tmp_path: Path
) -> None:
    user, project, repo = _registered(db, tmp_path)
    (repo / "config" / "secret.yaml").write_text("a: 1\n")
    (repo / "config" / "secret.yaml").chmod(0)

    with pytest.raises(UnprocessableError, match=r"'config/secret\.yaml'"):
        await _dispatch(db, user, project)


def _plain_subfolder(db: Session, tmp_path: Path) -> tuple[User, Project, Path]:
    user = add_user(db)
    outer = local_git_repo(tmp_path)
    folder = outer / "sub"
    folder.mkdir()
    (folder / "Snakefile").write_text("rule all:\n")
    git("add", "-A", cwd=outer)
    git("commit", "-m", "sub", cwd=outer)
    return user, registered_project(db, user, folder), outer


def _outer_state(outer: Path) -> tuple[object, ...]:
    return (
        *checkout_state(outer),
        git("status", "--porcelain", "--untracked-files=all", cwd=outer),
        git("for-each-ref", cwd=outer),
        (outer / ".git" / "info" / "exclude").read_bytes(),
    )


def _refused(db: Session, user: User, project: Project) -> str:
    """The reason the run is refused with, after checking none was queued."""
    access = editor_access(project, user)
    with pytest.raises(ConflictError) as refused:
        resolve_run_target(db, access=access, backend_name=add_backend(db).name)
    assert db.scalars(select(Run)).all() == []
    return refused.value.detail


def test_a_plain_folder_refuses_a_run(db: Session, tmp_path: Path) -> None:
    user = add_user(db)
    folder = tmp_path / "plain"
    folder.mkdir()
    (folder / "Snakefile").write_text("rule all:\n")
    project = registered_project(db, user, folder)

    assert _refused(db, user, project) == NO_GIT_DETAIL


def test_a_repository_without_a_commit_refuses_a_run(
    db: Session, tmp_path: Path
) -> None:
    user = add_user(db)
    folder = tmp_path / "unborn"
    folder.mkdir()
    git("init", "-b", "main", cwd=folder)
    (folder / "Snakefile").write_text("rule all:\n")
    project = registered_project(db, user, folder)

    assert _refused(db, user, project) == NO_GIT_DETAIL


async def test_a_fork_of_a_repository_without_an_origin_runs(
    db: Session, tmp_path: Path
) -> None:
    user, project, repo = _registered(db, tmp_path)
    git("remote", "remove", "origin", cwd=repo)
    copy, _ = fork.copy_project(db, project, user)
    fork.copy_project_files(project, copy, session_ids={})
    db.commit()
    access = editor_access(copy, user)

    backend, workflow = resolve_run_target(
        db, access=access, backend_name=add_backend(db).name
    )
    run = await dispatch_run(
        db, access=access, backend=backend, params=RunCreateParams(workflow=workflow)
    )

    assert copy.workflow_url is None
    assert db.get(Run, run.id).project_id == copy.id


async def _turn(db: Session, user: User, project: Project) -> None:
    session = add_session(db, user, project)
    create_session_dir(project, session.id)
    prompt = add_prompt(db, session)
    row = add_reply(db, prompt, None, status=MessageStatus.STREAMING)
    queue.enqueue(db, "turn", row.id, group_key=f"session:{session.id}")
    db.commit()
    sink = TurnSink(
        MemorySessionLog(),
        session.id,
        row.id,
        parts=(),
        handover_line=handover_line,
    )
    assert await sink.finish("complete")


async def test_a_plain_subfolder_leaves_the_outer_repository_alone(
    db: Session, tmp_path: Path
) -> None:
    user, project, outer = _plain_subfolder(db, tmp_path)
    access = editor_access(project, user)
    before = _outer_state(outer)

    # What registration does, then an upload's staging and a session.
    write_project_identity(project)
    _, staged = stage_upload(project, "model.nc")
    partial_upload_path(staged).write_text("data")
    finish_staged_upload(staged)
    await _turn(db, user, project)
    assert commit_pending(project.id, user_id=user.id) is None
    assert _refused(db, user, project) == NO_GIT_DETAIL
    assert _outer_state(outer) == before

    # The user's own upload shows like any file of theirs, and nothing else does.
    write_workdir_file(db, access, "model.nc", "data")
    after = _outer_state(outer)
    assert after[3] == "?? sub/model.nc"
    assert (*after[:3], *after[4:]) == (*before[:3], *before[4:])


@pytest.mark.parametrize(
    "args",
    [None, ["--keep-going"], ["--", "-s", "other.smk"]],
    ids=["none", "other", "targets"],
)
async def test_a_checkout_without_a_snakefile_refuses_a_run(
    db: Session, tmp_path: Path, args: list[str] | None
) -> None:
    user, project, repo = _registered(db, tmp_path)
    (repo / "Snakefile").unlink()

    with pytest.raises(ConflictError, match="folder has no Snakefile") as refused:
        await _dispatch(db, user, project, snakemake_args=args)
    # The assistant answers a not-ready code from the status, which is ready here.
    assert refused.value.code is None

    assert db.scalars(select(Run)).all() == []


@pytest.mark.parametrize(
    "args",
    [
        ["-s", "other.smk"],
        ["-psother.smk"],
        ["--snakefile=other.smk"],
        ["--snakef", "other.smk"],
    ],
    ids=["short", "cluster", "long", "abbreviated"],
)
async def test_a_run_that_names_its_snakefile_needs_no_default_one(
    db: Session, tmp_path: Path, args: list[str]
) -> None:
    user, project, repo = _registered(db, tmp_path)
    (repo / "Snakefile").rename(repo / "other.smk")

    run = await _dispatch(db, user, project, snakemake_args=args)

    assert db.get(Run, run.id).snakemake_args == args
