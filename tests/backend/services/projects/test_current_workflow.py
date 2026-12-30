"""The commit and origin of a folder are read from it when needed, not stored."""

from __future__ import annotations

import shutil
import subprocess
import uuid
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.models import (
    Project,
    ProjectMember,
    ProjectRole,
    Run,
    RunStatus,
    SourceState,
)
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.assistant.turn_input import build_turn_input
from pypsa_app.backend.services.projects.local import register_project_dir
from pypsa_app.backend.services.projects.project import (
    WorkflowPin,
    add_fork_project,
    current_workflow,
)
from pypsa_app.backend.services.projects.workflow import workflow_status
from pypsa_app.backend.services.runs.config_deviations import run_config_deviations
from pypsa_app.backend.services.study.gate import gate
from pypsa_app.backend.workdir.paths import project_dir
from tests.support.agent import seed_turn
from tests.support.agent_llm import seed_agent_models
from tests.support.git import git
from tests.support.knowledge import FIXTURE_TREE
from tests.support.settings import data_dir_apart
from tests.support.study import (
    GOOD_SPECS,
    bundle_doc,
    local_git_repo,
    settle_all,
    study_of,
)
from tests.support.users import admin_user

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

ORIGIN = "https://example.invalid/first.git"


@pytest.fixture
def settings_overrides(tmp_path_factory: pytest.TempPathFactory) -> dict[str, object]:
    return {
        "mode": "local",
        "app": {
            "knowledge_dir": str(FIXTURE_TREE),
            "default_model": "alpha",
            **data_dir_apart(tmp_path_factory),
        },
    }


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    repo = local_git_repo(tmp_path)
    git("remote", "add", "origin", ORIGIN, cwd=repo)
    return repo


@pytest.fixture
def project(db: Session, repo: Path) -> Project:
    return register_project_dir(db, repo, admin_user(db))


def _head(repo: Path) -> str:
    return git("rev-parse", "HEAD", cwd=repo)


def _commit(repo: Path) -> str:
    git("commit", "--allow-empty", "-m", "user work", cwd=repo)
    return _head(repo)


def test_registration_stores_neither_origin_nor_commit(
    db: Session, project: Project, repo: Path
) -> None:
    assert (project.workflow_url, project.workflow_sha) == (None, None)

    again = register_project_dir(db, repo, admin_user(db))

    assert again.id == project.id
    assert (again.workflow_url, again.workflow_sha) == (None, None)


async def test_the_status_reads_the_folders_commit_and_origin(
    project: Project, repo: Path
) -> None:
    before = await workflow_status(project)
    sha = _commit(repo)
    git("remote", "set-url", "origin", "https://example.invalid/second.git", cwd=repo)
    after = await workflow_status(project)

    assert before.workflow_url == ORIGIN
    assert (after.workflow_url, after.workflow_sha) == (
        "https://example.invalid/second.git",
        sha,
    )


def test_a_turn_reads_the_commit_once_at_its_start(
    db: Session, project: Project, repo: Path
) -> None:
    runtime_settings.write(db, {"agent.llm_api_key": "sk-test"}, actor="test")
    seed_agent_models(db, "default-model")
    message = seed_turn(db, user=admin_user(db), project=project)

    first = build_turn_input(db, message, [])
    sha = _commit(repo)
    second = build_turn_input(db, message, [])

    assert first.project.workflow_sha != sha
    assert second.project.workflow_sha == sha
    assert second.project.workflow_url == ORIGIN


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ("no-origin", ("checkout", False)),
        ("no-commit", ("plain", False)),
        ("plain", ("plain", False)),
        ("plain-inside", ("plain", True)),
    ],
)
def test_a_turn_says_what_kind_of_folder_it_works_in(
    db: Session, tmp_path: Path, state: str, expected: tuple[str, bool]
) -> None:
    runtime_settings.write(db, {"agent.llm_api_key": "sk-test"}, actor="test")
    seed_agent_models(db, "default-model")
    folder = tmp_path / "outer" / "folder"
    folder.mkdir(parents=True)
    if state == "no-origin":
        git("init", cwd=folder)
        git("commit", "--allow-empty", "-m", "init", cwd=folder)
    elif state == "no-commit":
        git("init", cwd=folder)
    elif state == "plain-inside":
        git("init", cwd=folder.parent)
    user = admin_user(db)
    project = Project(name="p", path=str(folder))
    project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.flush()

    turn = build_turn_input(db, seed_turn(db, user=user, project=project), [])

    info = turn.project
    assert (info.folder_kind, info.inside_repository) == expected


@pytest.mark.parametrize(
    ("source_state", "expected"), [(None, "empty"), (SourceState.UNFILLED, "checkout")]
)
def test_an_app_owned_project_is_empty_without_a_source(
    db: Session, source_state: SourceState | None, expected: str
) -> None:
    runtime_settings.write(db, {"agent.llm_api_key": "sk-test"}, actor="test")
    seed_agent_models(db, "default-model")
    user = admin_user(db)
    project = Project(name="p", source_state=source_state)
    project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.flush()

    turn = build_turn_input(db, seed_turn(db, user=user, project=project), [])

    assert turn.project.folder_kind == expected


def test_the_study_gate_checks_against_the_new_commit(
    db: Session, project: Project, repo: Path
) -> None:
    project.model_id = "alpha"
    study = settle_all(db, study_of(db, project), GOOD_SPECS)
    study.bundle = bundle_doc()
    db.commit()
    sha = _commit(repo)

    findings = gate(db, study, project).verdict.findings

    warned = [f.msg for f in findings if f.code == "anchor-mismatch"]
    assert warned
    assert sha[:8] in warned[0]


def test_deviations_compare_with_the_users_commit_at_the_run(
    db: Session, project: Project, repo: Path
) -> None:
    default = repo / "config" / "config.default.yaml"
    ran = _head(repo)
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow=str(repo),
        config_snapshot=default.read_text().replace("gurobi", "highs"),
        user_head_sha=ran,
        status=RunStatus.COMPLETED,
    )
    db.add(run)
    db.commit()
    default.write_text("run: {name: moved}\n")
    git("commit", "-am", "move on", cwd=repo)

    found = run_config_deviations(run)

    assert found.base_sha == ran
    assert {d.path for d in found.deviations} == {
        "solving.solver.name",
        "solving.solver.options",
    }


def test_deviations_of_an_app_owned_project_show_an_edited_default(
    db: Session, repo: Path
) -> None:
    pin = _head(repo)
    project = Project(name="owned", workflow_url=ORIGIN, workflow_sha=pin)
    db.add(project)
    db.flush()
    root = project_dir(project)
    shutil.copytree(repo, root)
    default = root / "config" / "config.default.yaml"
    default.write_text(default.read_text().replace("gurobi", "highs"))
    git("commit", "-am", "the app's commit", cwd=root)
    run = Run(
        project=project,
        workflow=ORIGIN,
        config_snapshot=default.read_text(),
        git_sha=_head(root),
        status=RunStatus.COMPLETED,
    )

    found = run_config_deviations(run)

    assert found.base_sha == pin
    assert "solving.solver.name" in {d.path for d in found.deviations}


def test_a_fork_is_pinned_at_the_folders_commit(
    db: Session, project: Project, repo: Path
) -> None:
    sha = _commit(repo)

    fork = add_fork_project(db, project, admin_user(db))

    assert (fork.workflow_url, fork.workflow_sha) == (ORIGIN, sha)


def test_a_folder_without_git_has_neither(db: Session, project: Project) -> None:
    subprocess.run(["rm", "-rf", f"{project.path}/.git"], check=True)

    assert current_workflow(project) == WorkflowPin(None, None)


def test_an_app_owned_project_returns_its_stored_values_without_git(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        pytest.fail("a git process was started")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    project = Project(name="p", workflow_url=ORIGIN, workflow_sha="a" * 40)

    assert current_workflow(project) == WorkflowPin(ORIGIN, "a" * 40)
