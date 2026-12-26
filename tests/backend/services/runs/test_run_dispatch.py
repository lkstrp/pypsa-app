"""The run row records the user who dispatched it."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import UnavailableError, UnprocessableError
from pypsa_app.backend.models import (
    AgentMessage,
    MessageStatus,
    Run,
    Study,
)
from pypsa_app.backend.services.assistant.turn_changes import TurnChanges
from pypsa_app.backend.services.projects.history import commit_pending
from pypsa_app.backend.services.runs.config_deviations import run_config_deviations
from pypsa_app.backend.services.runs.dispatch import (
    RunCreateParams,
    dispatch_run,
    resolve_run_target,
)
from pypsa_app.backend.workdir import history
from pypsa_app.backend.workdir.paths import project_dir
from tests.support.agent_monitors import add_session
from tests.support.git import block_app_ref, checkout_state, git
from tests.support.settings import EXEC_HOST_SETTINGS, settings_override
from tests.support.study import add_backend, local_git_repo, registered_project
from tests.support.template import downloads_fail
from tests.support.turns import add_prompt, add_reply, own_paths
from tests.support.users import add_user, editor_access

if TYPE_CHECKING:
    from pathlib import Path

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
    project.workflow_sha = git("rev-parse", "HEAD", cwd=repo)
    db.commit()
    return user, project, repo


async def _dispatch(db: Session, user: User, project: Project, **params) -> Run:
    return await dispatch_run(
        db,
        access=editor_access(project, user),
        backend=add_backend(db),
        params=RunCreateParams(workflow=project.path, **params),
    )


async def test_a_dispatch_commits_pending_changes_and_runs_that_commit(
    db: Session, tmp_path: Path
) -> None:
    user, project, repo = _registered(db, tmp_path)
    (repo / "Snakefile").write_text("rule changed:\n")
    before = checkout_state(repo)

    run = await _dispatch(db, user, project)

    recorded = git("rev-parse", "refs/pypsa-app/history", cwd=repo)
    assert run.git_sha == recorded
    assert recorded != project.workflow_sha
    assert git("show", f"{recorded}:Snakefile", cwd=repo) == "rule changed:"
    assert checkout_state(repo) == before


async def test_a_clean_projects_run_holds_the_pin(db: Session, tmp_path: Path) -> None:
    user, project, _repo = _registered(db, tmp_path)

    run = await _dispatch(db, user, project)

    assert run.git_sha == project.workflow_sha


async def test_config_deviations_still_compare_against_the_pin(
    db: Session, tmp_path: Path
) -> None:
    user, project, repo = _registered(db, tmp_path)
    default = repo / "config" / "config.default.yaml"
    default.write_text(default.read_text().replace("clusters:\n  - 5", "clusters: [9]"))

    run = await _dispatch(db, user, project, configfile="config/config.default.yaml")

    assert run.git_sha != project.workflow_sha
    found = run_config_deviations(run)
    assert found.base_sha == project.workflow_sha
    assert [d.path for d in found.deviations] == ["scenario.clusters"]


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
    assert run.git_sha == first
    diff = history.turn_diff(project, [reply.id])
    assert (diff.parent, diff.commit) == (project.workflow_sha, second)


async def test_a_users_own_edit_is_not_the_dispatching_turns(
    db: Session, tmp_path: Path
) -> None:
    user, project, repo = _registered(db, tmp_path)
    reply = _streaming_reply(db, user, project, own_paths("Snakefile"))
    (repo / "Snakefile").write_text("rule agent:\n")
    # The user saves a file while the agent is thinking.
    (repo / "notes.md").write_text("user edit\n")

    await _dispatch(db, user, project, agent_session_id=reply.session_id)

    db.refresh(project)
    diff = history.turn_diff(project, [reply.id])
    assert [f.path for f in diff.files] == ["Snakefile"]
    log = git("log", "-1", "--format=%an|%s", "refs/pypsa-app/history", cwd=repo)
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

    assert run.git_sha != project.workflow_sha


async def test_a_failing_commit_refuses_the_dispatch(
    db: Session, tmp_path: Path
) -> None:
    user, project, repo = _registered(db, tmp_path)
    (repo / "Snakefile").write_text("rule changed:\n")
    block_app_ref(repo)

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
