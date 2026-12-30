"""Recording a registry model's template on a new project, and its status."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from knowledge import Registry
from pypsa_app.backend.models import Project, WorkflowTemplate
from pypsa_app.backend.services.projects.local import register_project_dir
from pypsa_app.backend.services.projects.project import (
    add_fork_project,
    create_project,
)
from pypsa_app.backend.services.projects.workflow import (
    workflow_status,
)
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.paths import project_dir
from tests.support.git import git
from tests.support.hubstore import hub_bucket
from tests.support.knowledge import FIXTURE_TREE
from tests.support.settings import data_dir_apart, settings_override
from tests.support.study import local_git_repo
from tests.support.users import add_user, admin_user

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from sqlalchemy.orm import Session

MODEL = "alpha"
_WORKFLOW = Registry.open(FIXTURE_TREE).manifest(MODEL).workflow
COMMIT = _WORKFLOW.pinned_ref
REPO = _WORKFLOW.repository


def _published(db: Session) -> WorkflowTemplate:
    """Read the fixture tree and add a published template of its model."""
    settings_override(app={"knowledge_dir": str(FIXTURE_TREE), "default_model": MODEL})
    holder = Project(name="holder", instance_visible=False)
    db.add(holder)
    db.flush()
    template = WorkflowTemplate(
        model_id=MODEL,
        commit=COMMIT,
        pinned_ref=COMMIT,
        project_id=holder.id,
        version=1,
    )
    db.add(template)
    db.commit()
    return template


@pytest.fixture
def settings_overrides(tmp_path_factory: pytest.TempPathFactory) -> dict[str, object]:
    return {"app": data_dir_apart(tmp_path_factory)}


@pytest.fixture
def world(
    engine_db: Session, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Session, WorkflowTemplate]]:
    for _ in hub_bucket(monkeypatch):
        yield engine_db, _published(engine_db)


def test_a_bound_project_records_the_template_and_holds_only_the_app_dir(
    world,
) -> None:
    db, template = world

    project = create_project(db, admin_user(db), None, model_id=MODEL)

    assert project.template_id == template.id
    assert project.model_id == MODEL
    assert project.workflow_url == REPO
    assert project.workflow_ref == COMMIT
    assert project.workflow_sha == COMMIT
    assert project.source_state == "unfilled"
    assert [p.name for p in project_dir(project).iterdir()] == [".pypsa-app"]


def test_without_a_published_template_nothing_is_recorded(world) -> None:
    db, template = world
    template.version = None
    db.commit()

    project = create_project(db, admin_user(db), None, model_id=MODEL)

    assert project.template_id is None
    assert project.source_state is None
    assert project.workflow_url is None
    assert project.model_id == MODEL


def test_local_mode_binds_nothing(db: Session) -> None:
    if settings.store_bucket_enabled:
        pytest.skip("the postgres leg runs in server mode")
    _published(db)

    project = create_project(db, admin_user(db), None, model_id=MODEL)

    assert project.template_id is None
    assert project.source_state is None


def test_a_registered_project_binds_nothing(world, tmp_path: Path) -> None:
    db, _template = world
    checkout = tmp_path / "checkout"
    checkout.mkdir()

    project = create_project(db, admin_user(db), None, path=checkout, model_id=MODEL)

    assert project.template_id is None
    assert project.source_state is None


async def test_status_goes_unfilled_failed_then_ready(world) -> None:
    db, _template = world
    project = create_project(db, admin_user(db), None, model_id=MODEL)

    info = await workflow_status(project)
    assert (info.status, info.error) == ("unfilled", None)

    project.workflow_error = "boom"
    db.commit()
    info = await workflow_status(project)
    assert (info.status, info.error) == ("failed", "boom")

    project.workflow_error = None
    project.source_state = "filled"
    db.commit()
    info = await workflow_status(project)
    assert info.status == "ready"


def test_a_fork_keeps_the_binding(world) -> None:
    db, template = world
    owner = admin_user(db)
    source = create_project(db, owner, None, model_id=MODEL)

    fork = add_fork_project(db, source, owner)

    assert fork.template_id == template.id
    assert fork.source_state == "unfilled"


def test_a_fork_of_a_registered_folder_is_pinned_at_its_head(
    engine_db: Session, tmp_path: Path
) -> None:
    owner = add_user(engine_db)
    repo = local_git_repo(tmp_path)
    source = register_project_dir(engine_db, repo, owner)
    git("commit", "-q", "--allow-empty", "-m", "own", cwd=repo)

    fork = add_fork_project(engine_db, source, owner)

    assert fork.workflow_sha == git("rev-parse", "HEAD", cwd=repo)
    assert fork.workflow_sha != source.workflow_sha
