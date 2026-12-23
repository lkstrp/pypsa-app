"""The workflow status of a project, and the repository-url helpers."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from knowledge import Registry
from pypsa_app.backend.models import Project
from pypsa_app.backend.services.projects.workflow import workflow_status
from pypsa_app.backend.workdir.paths import has_workflow, project_dir
from pypsa_app.backend.workflows.selection import (
    default_workflow_url,
    model_for_repo_url,
    normalize_repo_url,
)
from tests.support.git import git, mark_checkout, seed_workflow
from tests.support.knowledge import FIXTURE_TREE
from tests.support.settings import settings_override

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session


def _make_local_repo(tmp_path: Path, *, branch: str = "master") -> Path:
    """A tiny local git repo on ``branch``, usable as a checkout source."""
    repo = tmp_path / "origin"
    repo.mkdir()
    git("init", "-b", branch, cwd=repo)
    (repo / "Snakefile").write_text("rule all:\n    shell: 'true'\n")
    git("add", "-A", cwd=repo)
    git("commit", "-m", "init", cwd=repo)
    return repo


@pytest.fixture
def fixture_registry() -> None:
    settings_override(
        app={"knowledge_dir": str(FIXTURE_TREE), "default_model": "alpha"}
    )


@pytest.mark.usefixtures("fixture_registry")
def test_a_manifest_repository_maps_back_to_its_model() -> None:
    url = Registry.open(FIXTURE_TREE).manifest("alpha").workflow.repository

    assert model_for_repo_url(url) == "alpha"
    assert model_for_repo_url(url.upper().removesuffix(".GIT")) == "alpha"
    assert model_for_repo_url("https://example.com/other.git") is None
    assert model_for_repo_url(None) is None


def test_normalize_repo_url_ignores_git_suffix_slash_and_case() -> None:
    assert normalize_repo_url("https://GitHub.com/Org/Repo.git/") == (
        "https://github.com/org/repo"
    )
    assert normalize_repo_url("https://github.com/org/repo") == (
        "https://github.com/org/repo"
    )


def test_normalize_repo_url_maps_ssh_remotes_to_https() -> None:
    assert normalize_repo_url("git@github.com:Org/Repo.git") == (
        "https://github.com/org/repo"
    )
    assert normalize_repo_url("ssh://git@github.com/Org/Repo.git") == (
        "https://github.com/org/repo"
    )


def test_default_workflow_url_is_the_default_models_repository() -> None:
    settings_override(
        app={"knowledge_dir": str(FIXTURE_TREE), "default_model": "alpha"}
    )

    assert default_workflow_url() == (
        Registry.open(FIXTURE_TREE).manifest("alpha").workflow.repository
    )


# --- workflow_status ---------------------------------------------------------


async def test_workflow_status_is_ready_with_branch_for_a_branch_checkout(
    db: Session, tmp_path: Path
) -> None:
    """A live branch shows up on a checkout built the way registration adopts
    one: a plain `git clone`, left on its branch."""
    repo = _make_local_repo(tmp_path, branch="feature")
    project = Project(name="p", path=str(tmp_path / "checkout"))
    db.add(project)
    db.commit()
    git("clone", str(repo), str(project_dir(project)), cwd=tmp_path)
    # `ready` gates a provisioned project on the row's own sha, but a
    # registered project (`path` set) is ready off the checkout alone; set
    # the sha anyway since registration itself always tries to record one.
    project.workflow_sha = git("rev-parse", "HEAD", cwd=project_dir(project))
    db.commit()

    info = await workflow_status(project)

    assert info.status == "ready"
    assert info.branch == "feature"


async def test_workflow_status_is_ready_for_a_registered_project_with_an_unborn_head(
    db: Session, tmp_path: Path
) -> None:
    """Registration records `workflow_sha` from whatever HEAD it found, which
    is `None` for a bare `git init` dir with no commits yet. A registered
    project must still read `ready` off the checkout alone, or the UI would
    call it unusable."""
    project = Project(name="p", path=str(tmp_path / "checkout"))
    db.add(project)
    db.commit()
    dest = project_dir(project)
    dest.mkdir(parents=True)
    git("init", "-b", "main", cwd=dest)
    assert project.workflow_sha is None

    info = await workflow_status(project)

    assert info.status == "ready"
    assert info.branch is None


async def test_workflow_status_branch_is_none_for_a_detached_checkout(
    db: Session, tmp_path: Path
) -> None:
    repo = _make_local_repo(tmp_path)
    project = Project(name="p")
    db.add(project)
    db.commit()
    project_id = project.id
    sha = seed_workflow(project_id, repo)
    git("checkout", "--detach", sha, cwd=project_dir(project))
    # seed_workflow wrote the sha through its own session; this test's
    # object needs a refresh to see it before the `ready` gate reads it.
    db.refresh(project)

    info = await workflow_status(project)

    assert info.status == "ready"
    assert info.branch is None


async def test_workflow_status_is_absent_with_nothing(db: Session) -> None:
    project = Project(name="p")
    db.add(project)
    db.commit()

    info = await workflow_status(project)

    assert info.status == "absent"


def test_a_provisioned_checkout_without_a_sha_is_not_ready(db: Session) -> None:
    """A `git init` has landed but the sha is not recorded yet."""
    project = Project(name="p")
    db.add(project)
    db.commit()
    mark_checkout(project_dir(project))

    assert not has_workflow(project)

    project.workflow_sha = "a" * 40
    assert has_workflow(project)


def test_a_registered_checkout_without_a_sha_is_ready(
    db: Session, tmp_path: Path
) -> None:
    """Registration records no sha for an unborn HEAD."""
    root = tmp_path / "registered"
    mark_checkout(root)
    project = Project(name="p", path=str(root))
    db.add(project)
    db.commit()

    assert project.workflow_sha is None
    assert has_workflow(project)
