"""What a delivery commits to a project's history, and who is credited."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.models import RunStatus, utcnow
from pypsa_app.backend.services.projects.history import commit_pending
from pypsa_app.backend.services.runs import delivery
from pypsa_app.backend.workdir import history
from tests.support.delivery import fetched_of, folder_project, folder_run
from tests.support.git import git, history_ref_of

if TYPE_CHECKING:
    from pypsa_app.backend.models import Project

FILES = {"Snakefile": "rule all:\n", "a.txt": "a\n", "b.txt": "b\n", ".gitignore": ""}


@pytest.fixture
def world(engine_db, tmp_path: Path):
    user, project, wd = folder_project(engine_db, tmp_path, FILES)
    user.username = "ada"
    engine_db.commit()
    run = folder_run(engine_db, project, user, configfile="config.yaml")
    run.git_sha = "f" * 40
    engine_db.commit()
    return engine_db, user, project, wd, run


def _log(project: Project) -> list[str]:
    ref = history_ref_of(project.id)
    out = git("log", "--format=%s", "--name-only", ref, cwd=Path(project.path))
    return out.split("\n")


async def test_a_delivery_commits_the_runs_files_alone(world) -> None:
    db, user, project, wd, run = world
    (wd / "b.txt").write_text("mine\n")
    fetched = fetched_of(
        project,
        run.id,
        base={"a.txt": "a\n", "b.txt": "b\n"},
        run={"a.txt": "a2\n", "b.txt": "b2\n"},
    )
    await delivery.apply_fetched(str(run.id), wd, fetched)
    tip = history.tip(project)
    assert _log(project)[:3] == ["Files written by run config.yaml", "", "a.txt"]
    await delivery.apply_fetched(str(run.id), wd, fetched)
    assert history.tip(project) == tip

    delivery.settle_delivery(run.id, "delivered", None)
    run.status = RunStatus.COMPLETED
    run.completed_at = utcnow()
    db.commit()
    commit_pending(project.id, user_id=user.id)

    assert _log(project)[:3] == ["Changes made outside the app", "", "b.txt"]
    db.refresh(run)
    assert run.git_sha == "f" * 40


async def test_a_folder_run_is_not_credited_with_an_edit(world) -> None:
    db, user, project, wd, run = world
    run.status = RunStatus.COMPLETED
    (wd / "a.txt").write_text("mine\n")
    run.completed_at = utcnow()
    db.commit()

    commit_pending(project.id, user_id=user.id)

    assert _log(project)[0] == "Changes made outside the app"
