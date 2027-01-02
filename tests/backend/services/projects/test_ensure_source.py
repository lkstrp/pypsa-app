"""Filling a template-bound project's source, the seam every trigger goes through."""

from __future__ import annotations

import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session as OrmSession

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.models import (
    MessageStatus,
    Project,
    StorePublishRequest,
    StoreSnapshot,
    WorkflowTemplate,
)
from pypsa_app.backend.services.assistant.turn_changes import TurnChanges
from pypsa_app.backend.services.projects.fork import copy_project, copy_project_files
from pypsa_app.backend.services.projects.locks import (
    ToolCallRunningError,
    workdir_lock,
)
from pypsa_app.backend.services.projects.publish import (
    ensure_current,
    publish_project,
    request_publish,
)
from pypsa_app.backend.services.projects.source import (
    ensure_source,
    ensure_source_for_paths,
    fill_project,
)
from pypsa_app.backend.services.projects.workflow import workflow_state
from pypsa_app.backend.services.store.snapshots import adopt_template
from pypsa_app.backend.services.store.tier import durable_tier
from pypsa_app.backend.workdir.paths import local_store, project_dir
from tests.support.agent_monitors import add_session
from tests.support.git import git
from tests.support.gitstate import (
    assert_fsck_clean,
    commit_file,
    commit_on_app_ref,
    git_state,
)
from tests.support.hubstore import current_files
from tests.support.template import evict_bundles, failed_fill
from tests.support.tool_calls import running_tool_call
from tests.support.turns import add_prompt, add_reply
from tests.support.users import admin_user
from tests.support.worlds import single_connection

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy import Engine
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import User


@pytest.fixture
def world(
    unfilled_env: tuple[Session, User, Project],
) -> tuple[Session, Project, str]:
    db, _user, project = unfilled_env
    return db, project, project.workflow_sha


def _snapshots(db: Session, project: Project) -> list[StoreSnapshot]:
    db.expire_all()
    return list(
        db.scalars(
            sa.select(StoreSnapshot)
            .where(StoreSnapshot.project_id == project.id)
            .order_by(StoreSnapshot.version)
        )
    )


def test_fill_places_the_pinned_tree_with_a_clean_git_state(world) -> None:
    db, project, commit = world

    assert ensure_source(project.id) is True

    db.refresh(project)
    root = project_dir(project)
    assert (root / "Snakefile").read_text() == "rule all:\n    input: []\n"
    assert (root / "config" / "config.yaml").read_text() == "run: {}\n"
    assert git("rev-parse", "HEAD", cwd=root) == commit
    assert git("status", "--porcelain", cwd=root) == ""
    assert project.source_state == "filled"
    assert project.workflow_error is None
    snaps = _snapshots(db, project)
    assert [(s.version, s.cause.value) for s in snaps] == [(1, "template")]
    assert project.snapshot_version == 1
    assert workflow_state(project) == ("ready", None)


@pytest.mark.parametrize(
    ("name", "content", "tracked"),
    [
        pytest.param("Snakefile", "mine\n", True, id="edited-tracked-file"),
        pytest.param("notes.txt", "keep\n", False, id="added-upload"),
        pytest.param(
            "Snakefile",
            "rule all:\n    input: []\n",
            True,
            id="same-content-as-tracked-file",
        ),
    ],
)
def test_a_fill_over_own_files_keeps_the_templates_git_state(
    world,
    name: str,
    content: str,
    tracked: bool,  # noqa: FBT001
) -> None:
    db, project, commit = world
    (project_dir(project) / name).write_text(content)

    ensure_source(project.id)

    snap = _snapshots(db, project)[-1]
    assert (snap.cause.value, snap.git_sha) == ("template", commit)
    assert current_files(db, project.id)[name].tracked is tracked


def test_adoption_checks_no_file_blob_the_template_committed(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project, _commit = world
    heads: list[str] = []
    tier = durable_tier()
    real = tier.head_blob

    def head(digest: str) -> int | None:
        heads.append(digest)
        return real(digest)

    monkeypatch.setattr(tier, "head_blob", head)

    template = db.get(WorkflowTemplate, project.template_id)
    adopt_template(db, tier, project.id, template)

    bundle = _snapshots(db, project)[0].bundle_hash
    assert set(heads) == {bundle}


def test_a_file_written_before_the_fill_wins_over_the_template(world) -> None:
    db, project, _commit = world
    root = project_dir(project)
    (root / "Snakefile").write_text("mine\n")
    (root / "notes.txt").write_text("keep\n")

    assert ensure_source(project.id) is True

    assert (root / "Snakefile").read_text() == "mine\n"
    assert (root / "notes.txt").read_text() == "keep\n"
    assert (root / "config" / "config.yaml").exists()
    db.refresh(project)
    snaps = _snapshots(db, project)
    assert snaps[-1].cause.value == "template"
    assert snaps[-1].version == project.snapshot_version


def test_a_first_fill_keeps_the_app_dirs_unpublished_files(world) -> None:
    _db, project, _commit = world
    app = project_dir(project) / ".pypsa-app"
    staged = app / "uploads" / "a" / "net.nc"
    staged.parent.mkdir(parents=True)
    staged.write_text("staged\n")
    identity = (app / "project.json").read_text()

    assert ensure_source(project.id) is True

    assert staged.read_text() == "staged\n"
    assert (app / "project.json").read_text() == identity


def test_a_fill_over_an_empty_git_dir_leaves_a_checkout(world) -> None:
    _db, project, commit = world
    root = project_dir(project)
    (root / ".git").mkdir()

    assert ensure_source(project.id) is True

    assert git("rev-parse", "HEAD", cwd=root) == commit
    assert git("status", "--porcelain", cwd=root) == ""


def test_a_file_at_a_template_folders_path_wins_over_the_folder(world) -> None:
    _db, project, _commit = world
    (project_dir(project) / "config").write_text("mine\n")

    assert ensure_source(project.id) is True

    assert (project_dir(project) / "config").read_text() == "mine\n"
    assert (project_dir(project) / "Snakefile").exists()


def test_a_file_beneath_a_template_files_path_wins_over_the_file(world) -> None:
    _db, project, _commit = world
    (project_dir(project) / "Snakefile").mkdir()
    (project_dir(project) / "Snakefile" / "a.smk").write_text("mine\n")

    assert ensure_source(project.id) is True

    assert (project_dir(project) / "Snakefile" / "a.smk").read_text() == "mine\n"
    assert (project_dir(project) / "config" / "config.yaml").exists()


def test_a_fork_of_an_unfilled_project_fills(world) -> None:
    db, project, _commit = world
    request_publish(db, project.id, cause="turn")
    db.commit()
    publish_project(project.id)
    db.refresh(project)
    fork, _ids = copy_project(db, project, admin_user(db))
    db.commit()
    copy_project_files(project, fork, session_ids={})

    assert ensure_source(fork.id) is True

    assert (project_dir(fork) / "Snakefile").exists()
    assert (project_dir(fork) / ".pypsa-app" / "project.json").exists()


def test_a_failed_fill_records_the_error_and_a_retry_succeeds(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project, _commit = world
    refused = failed_fill(project.id, monkeypatch)
    assert "bucket down" not in refused.detail
    db.refresh(project)
    assert project.source_state == "unfilled"
    shown = "An unexpected error occurred"
    assert project.workflow_error == shown
    assert workflow_state(project) == ("failed", shown)

    assert ensure_source(project.id) is True

    db.refresh(project)
    assert project.source_state == "filled"
    assert project.workflow_error is None
    assert [s.cause.value for s in _snapshots(db, project)].count("template") == 1


def test_a_retry_keeps_a_file_written_after_a_failed_fill(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project, _commit = world
    root = project_dir(project)
    failed_fill(project.id, monkeypatch)
    (root / "notes.txt").write_text("keep\n")

    assert ensure_source(project.id) is True

    assert (root / "notes.txt").read_text() == "keep\n"
    assert (root / "Snakefile").exists()
    publish_project(project.id)
    assert "notes.txt" in current_files(db, project.id)


def test_a_pending_publish_request_does_not_fail_the_fill(world) -> None:
    db, project, _commit = world
    (project_dir(project) / "notes.txt").write_text("keep\n")
    request_publish(db, project.id, cause="turn")
    db.commit()

    assert ensure_source(project.id) is True

    assert (project_dir(project) / "Snakefile").exists()
    db.refresh(project)
    assert project.source_state == "filled"
    # The fill spent the open request and asked for one for its own commit.
    left = db.scalars(
        sa.select(StorePublishRequest.cause).where(
            StorePublishRequest.project_id == project.id
        )
    ).all()
    assert left == ["write"]


def test_a_fill_commits_what_is_pending_as_no_turns_work(world) -> None:
    db, project, commit = world
    session = add_session(db, admin_user(db), project)
    changes = TurnChanges()
    changes.start_writing()
    add_reply(db, add_prompt(db, session), changes, status=MessageStatus.STREAMING)
    root = project_dir(project)
    (root / "notes.txt").write_text("keep\n")

    ensure_source(project.id)

    assert git("rev-parse", "HEAD^", cwd=root) == commit
    log = git("log", "-1", "--format=%s|%(trailers:only)", cwd=root)
    assert log.strip() == "Changes made outside the app|"


def test_a_request_on_an_empty_project_does_not_fail_the_fill(world) -> None:
    db, project, _commit = world
    request_publish(db, project.id, cause="turn")
    db.commit()

    assert ensure_source(project.id) is True

    assert (project_dir(project) / "Snakefile").exists()


def test_an_edit_and_its_request_during_a_fill_survive_it(world) -> None:
    db, project, _commit = world
    snakefile = project_dir(project) / "Snakefile"

    def edit(_session: Session) -> None:
        if snakefile.exists():
            return
        with new_session() as other:
            if other.get_one(Project, project.id).snapshot_version is None:
                return
            snakefile.write_text("mine\n")
            request_publish(other, project.id, cause="turn")
            other.commit()

    # The first commit that gives the project a snapshot adopts the template.
    sa.event.listen(OrmSession, "after_commit", edit)
    try:
        assert ensure_source(project.id) is True
    finally:
        sa.event.remove(OrmSession, "after_commit", edit)

    assert snakefile.read_text() == "mine\n"
    assert (project_dir(project) / "config" / "config.yaml").exists()
    publish_project(project.id)
    db.expire_all()
    assert current_files(db, project.id)["Snakefile"].size == len("mine\n")


@pytest.mark.parametrize("job_first", [False, True])
def test_a_retry_publishes_the_edits_of_an_open_request(
    world, monkeypatch: pytest.MonkeyPatch, *, job_first: bool
) -> None:
    db, project, _commit = world
    failed_fill(project.id, monkeypatch)
    (project_dir(project) / "Snakefile").write_text("mine\n")
    request_publish(db, project.id, cause="turn")
    db.commit()
    if job_first:
        publish_project(project.id)

    assert ensure_source(project.id) is True

    assert (project_dir(project) / "Snakefile").read_text() == "mine\n"
    assert (project_dir(project) / "config" / "config.yaml").exists()
    db.expire_all()
    assert current_files(db, project.id)["Snakefile"].size == len("mine\n")


def test_concurrent_triggers_fill_once(world) -> None:
    db, project, _commit = world
    results: list[bool] = []

    def run() -> None:
        results.append(ensure_source(project.id))

    threads = [threading.Thread(target=run) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(results) == [False, True]
    assert [s.cause.value for s in _snapshots(db, project)] == ["template"]


def test_a_fill_that_waited_too_long_is_no_failed_fill(world) -> None:
    db, project, _commit = world

    with (
        workdir_lock(project.id, wait=None),
        pytest.raises(UnavailableError, match="being prepared or published"),
    ):
        ensure_source(project.id, wait=0)

    db.refresh(project)
    assert project.workflow_error is None
    assert workflow_state(project)[0] != "failed"


def test_a_fill_that_meets_a_running_tool_call_is_no_failed_fill(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, project, _commit = world

    with running_tool_call(project.id), monkeypatch.context() as patch:
        # A wait of 0 never sleeps, for neither lock.
        patch.setattr(time, "sleep", lambda _seconds: pytest.fail("waited"))
        with pytest.raises(ToolCallRunningError):
            ensure_source(project.id, wait=0)

    db.refresh(project)
    assert project.workflow_error is None
    assert workflow_state(project)[0] != "failed"
    assert not (project_dir(project) / "Snakefile").exists()
    assert ensure_source(project.id) is True


def test_a_failed_fill_stays_failed_once_the_template_is_gone(world) -> None:
    db, project, _commit = world
    project.template_id = None
    db.commit()

    with pytest.raises(UnavailableError):
        ensure_source(project.id)

    db.refresh(project)
    assert workflow_state(project) == ("failed", project.workflow_error)


def test_paths_fill_only_when_the_template_has_one(world) -> None:
    db, project, _commit = world

    assert ensure_source_for_paths(db, project, ["results/net.nc"]) is False
    assert not (project_dir(project) / "Snakefile").exists()

    assert ensure_source_for_paths(db, project, ["results/net.nc", "config"]) is True
    assert (project_dir(project) / "config" / "config.yaml").exists()


def test_a_project_without_a_template_is_a_no_op(world) -> None:
    db, project, _commit = world
    project.template_id = None
    project.source_state = None
    db.commit()

    assert ensure_source(project.id) is False
    assert ensure_source_for_paths(db, project, ["Snakefile"]) is False
    assert _snapshots(db, project) == []


def test_a_registered_project_is_a_no_op(world, tmp_path: Path) -> None:
    db, project, _commit = world
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    project.path = str(checkout)
    db.commit()

    assert ensure_source(project.id) is False
    assert _snapshots(db, project) == []


def test_a_waiting_fill_leaves_the_only_connection_free(
    world, db_engine: Engine
) -> None:
    db, project, _commit = world
    project_id = project.id
    db.commit()
    let_go = threading.Event()

    def fill() -> None:
        with new_session() as mine:
            sa.event.listen(mine, "after_commit", lambda _s: let_go.set())
            fill_project(mine, mine.get_one(Project, project_id), wait=2)

    with (
        workdir_lock(project_id, wait=None),
        single_connection(db_engine),
        ThreadPoolExecutor(1) as pool,
    ):
        waiter = pool.submit(fill)
        assert let_go.wait(timeout=10), "the fill kept its transaction open"

        with new_session() as other:
            assert other.get_one(Project, project_id).workflow_error is None
        assert not waiter.done(), "the query only ran once the wait had ended"

        with pytest.raises(UnavailableError, match="being prepared or published"):
            waiter.result(timeout=30)


def _on_a_second_hub(project: Project) -> Path:
    """Rebuild the project where neither its workdir nor any bundle is cached."""
    root = project_dir(project)
    shutil.rmtree(root)
    evict_bundles()
    ensure_current(project.id)
    return root


def _add_history(root: Path) -> dict[str, object]:
    """Commit on a new branch, anchor a turn, and return the state to get back."""
    git("switch", "-q", "-c", "work", cwd=root)
    commit_file(root, "added.txt", "mine\n")
    (root / "f.txt").write_text("plain\n")
    commit_on_app_ref(root, "history", "edited\n")
    return git_state(root)


def _bundles(db: Session, project: Project) -> list[str | None]:
    return [s.bundle_hash for s in _snapshots(db, project)]


def _template_bundle(db: Session, project: Project) -> str | None:
    template = db.get_one(WorkflowTemplate, project.template_id)
    return _bundles(db, db.get_one(Project, template.project_id))[-1]


def _fetched_the_templates(db: Session, project: Project) -> bool:
    """Whether the rebuild needed the template's bundle, as only a thin one does."""
    digest = _template_bundle(db, project)
    assert digest is not None
    return local_store().local_path(digest).exists()


def test_an_untouched_fill_restores_on_a_second_hub(world) -> None:
    _db, project, _commit = world
    ensure_source(project.id)
    before = git_state(project_dir(project))

    root = _on_a_second_hub(project)

    assert git_state(root) == before


def test_history_added_to_a_fill_restores_on_a_second_hub(world) -> None:
    db, project, _commit = world
    ensure_source(project.id)
    before = _add_history(project_dir(project))
    publish_project(project.id)
    assert _bundles(db, project)[-1] != _template_bundle(db, project)

    root = _on_a_second_hub(project)

    assert _fetched_the_templates(db, project)
    assert git_state(root) == before
    assert_fsck_clean(root)


def test_an_edit_after_the_fill_keeps_the_templates_bundle(world) -> None:
    db, project, _commit = world
    ensure_source(project.id)
    (project_dir(project) / "Snakefile").write_text("mine\n")

    publish_project(project.id)

    assert _bundles(db, project) == [_template_bundle(db, project)] * 2


def test_history_added_to_a_fork_of_a_fill_restores_on_a_second_hub(world) -> None:
    db, project, _commit = world
    ensure_source(project.id)
    db.refresh(project)
    fork, _ids = copy_project(db, project, admin_user(db))
    db.commit()
    copy_project_files(project, fork, session_ids={})
    before = _add_history(project_dir(fork))
    publish_project(fork.id)

    root = _on_a_second_hub(fork)

    assert _fetched_the_templates(db, fork)
    assert git_state(root) == before
    assert_fsck_clean(root)


def test_a_project_without_a_template_restores_on_a_second_hub(world) -> None:
    db, project, _commit = world
    ensure_source(project.id)
    db.refresh(project)
    project.template_id = None
    db.commit()
    before = _add_history(project_dir(project))
    publish_project(project.id)

    root = _on_a_second_hub(project)

    assert git_state(root) == before
