"""A registered folder without git: files and chat work, history needs git."""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import ConflictError
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import AgentMessage, MessageStatus
from pypsa_app.backend.services.assistant.session_log import MemorySessionLog
from pypsa_app.backend.services.assistant.turn_sink import TurnSink, tip_tree
from pypsa_app.backend.services.assistant.turn_undo import undo_turn
from pypsa_app.backend.services.projects.history import commit_pending
from pypsa_app.backend.services.projects.history_bundle import bundle_response
from pypsa_app.backend.services.projects.workdir import write_workdir_file
from pypsa_app.backend.services.projects.workflow import workflow_state
from pypsa_app.backend.workdir import git as workdir_git
from pypsa_app.backend.workdir.networks import scan_networks
from pypsa_app.backend.workdir.paths import (
    APP_DIR,
    GIT_UNREADABLE_DETAIL,
    NO_GIT_DETAIL,
    WorkflowNotReadyError,
    ensure_app_dir,
    folder_present,
    has_git,
    has_workflow,
    require_git,
)
from pypsa_app.backend.workdir.tree import list_workdir
from tests.support.agent import handover_line
from tests.support.agent_monitors import add_session
from tests.support.git import git, mark_checkout
from tests.support.turns import add_prompt, own_paths
from tests.support.users import add_project, admin_user, editor_access

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    root = tmp_path / "plain"
    root.mkdir()
    return root


@pytest.fixture
def project(engine_db: Session, folder: Path) -> Project:
    project = add_project(engine_db, admin_user(engine_db))
    project.path = str(folder)
    engine_db.commit()
    return project


def test_a_plain_folder_is_there_and_has_neither_git_nor_workflow(
    project: Project, folder: Path
) -> None:
    assert folder_present(project)
    assert not has_git(project)
    assert not has_workflow(project)
    with pytest.raises(ConflictError) as refused:
        require_git(project)
    assert refused.value.detail == NO_GIT_DETAIL


@pytest.mark.parametrize(
    "snakefile",
    ["Snakefile", "snakefile", "workflow/Snakefile", "workflow/snakefile"],
)
def test_a_snakefile_is_a_workflow_with_or_without_git(
    project: Project, folder: Path, snakefile: str
) -> None:
    (folder / snakefile).parent.mkdir(exist_ok=True)
    (folder / snakefile).write_text("rule all:\n")

    assert has_workflow(project)
    assert not has_git(project)


def test_a_missing_folder_is_not_ready(project: Project, folder: Path) -> None:
    folder.rmdir()

    assert not folder_present(project)
    with pytest.raises(WorkflowNotReadyError):
        require_git(project)


def test_an_unfilled_app_owned_project_is_not_ready_rather_than_without_git(
    engine_db: Session,
) -> None:
    project = add_project(engine_db, admin_user(engine_db))

    assert not folder_present(project)
    with pytest.raises(WorkflowNotReadyError):
        require_git(project)


def test_upload_listing_and_scan_work(
    engine_db: Session, project: Project, folder: Path
) -> None:
    access = editor_access(project, admin_user(engine_db))

    write_workdir_file(engine_db, access, "model.nc", "data")

    assert "model.nc" in [entry.name for entry in list_workdir(project)]
    assert [source.path for source in scan_networks(project).sources] == ["model.nc"]
    assert workdir_git.current_branch(project) is None
    with pytest.raises(ConflictError, match="git repository"):
        bundle_response(project.id, scratch_dir=folder.parent / "scratch")


def _names(folder: Path) -> set[str]:
    return {child.name for child in folder.iterdir()}


async def test_a_turn_writes_a_file_without_diff_error_or_undo(
    engine_db: Session, project: Project, folder: Path
) -> None:
    user = admin_user(engine_db)
    access = editor_access(project, user)
    session = add_session(engine_db, user, project)
    prompt = add_prompt(engine_db, session)
    row = AgentMessage(
        session_id=session.id,
        role="assistant",
        parts={},
        status=MessageStatus.STREAMING,
        prompt_id=prompt.id,
        turn_changes=own_paths("note.md").to_record(),
    )
    engine_db.add(row)
    engine_db.flush()
    queue.enqueue(engine_db, "turn", row.id, group_key=f"session:{session.id}")
    engine_db.commit()
    write_workdir_file(engine_db, access, "note.md", "hi", turn_id=row.id)
    sink = TurnSink(
        MemorySessionLog(),
        session.id,
        row.id,
        parts=(),
        handover_line=handover_line,
    )

    assert await sink.finish("complete")

    engine_db.expire_all()
    assert row.status == MessageStatus.COMPLETE
    assert row.failure is None
    assert tip_tree(project.id) is None
    assert commit_pending(project.id, user_id=user.id) is None
    for part in row.parts["parts"]:
        assert part.get("commit") is None
    with pytest.raises(ConflictError) as refused:
        undo_turn(engine_db, access, session.id, row.id)
    assert refused.value.detail == NO_GIT_DETAIL
    assert _names(folder) - {APP_DIR} == {"note.md"}


def test_the_first_commit_turns_history_on(project: Project, folder: Path) -> None:
    (folder / "a.py").write_text("x\n")
    git("init", "-b", "main", cwd=folder)
    assert not has_git(project)
    assert commit_pending(project.id, user_id=None) is None

    git("add", "a.py", cwd=folder)
    git("commit", "-m", "first", cwd=folder)

    assert has_git(project)
    assert commit_pending(project.id, user_id=None) is not None


def test_a_checkout_without_a_commit_has_no_git(project: Project, folder: Path) -> None:
    mark_checkout(folder)

    assert not has_git(project)


def test_a_damaged_repository_is_not_called_a_folder_without_git(
    project: Project, folder: Path
) -> None:
    (folder / "Snakefile").write_text("rule all:\n")
    git("init", "-b", "main", cwd=folder)
    git("commit", "--allow-empty", "-m", "first", cwd=folder)
    shutil.rmtree(folder / ".git" / "refs")

    with pytest.raises(ConflictError) as refused:
        require_git(project)
    assert refused.value.detail == GIT_UNREADABLE_DETAIL
    assert workflow_state(project) == ("absent", GIT_UNREADABLE_DETAIL)


@pytest.mark.parametrize("snakefile", [True, False], ids=["snakefile", "none"])
def test_a_plain_folder_reports_the_missing_git(
    project: Project, folder: Path, *, snakefile: bool
) -> None:
    if snakefile:
        (folder / "Snakefile").write_text("rule all:\n")

    assert workflow_state(project) == ("absent", NO_GIT_DETAIL)


def test_a_checkout_without_a_default_snakefile_still_reports_a_workflow(
    project: Project, folder: Path
) -> None:
    git("init", "-b", "main", cwd=folder)
    git("commit", "--allow-empty", "-m", "first", cwd=folder)

    assert workflow_state(project) == ("ready", None)


def test_the_app_dir_hides_itself_where_there_is_no_git(
    project: Project, folder: Path
) -> None:
    ignore = ensure_app_dir(project) / ".gitignore"

    assert ignore.read_text() == "*\n"
    ignore.write_text("mine\n")
    ensure_app_dir(project)
    assert ignore.read_text() == "mine\n"


def test_the_app_dir_of_a_checkout_gets_no_gitignore(
    project: Project, folder: Path
) -> None:
    git("init", "-b", "main", cwd=folder)

    assert not (ensure_app_dir(project) / ".gitignore").exists()
