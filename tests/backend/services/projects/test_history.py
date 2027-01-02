"""Pending changes of a project become commits by whoever made them."""

from __future__ import annotations

import errno
import os
import shutil
import sys
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor, wait
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from pypsa_app.backend.bucket import bucket
from pypsa_app.backend.database import get_engine, new_session
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.models import (
    MessageStatus,
    Project,
    ProjectMember,
    ProjectRole,
    RunStatus,
    StorePublishRequest,
    User,
    WorkdirWrite,
    utcnow,
)
from pypsa_app.backend.services.assistant.turn_changes import TurnChanges
from pypsa_app.backend.services.projects.history import (
    commit_pending,
    commit_run,
    user_identity,
)
from pypsa_app.backend.services.projects.publish import (
    _write_marker,
    ensure_current,
    publish_project,
)
from pypsa_app.backend.services.projects.workdir import (
    upload_workdir_file,
    write_workdir_file,
)
from pypsa_app.backend.workdir.paths import store_dir
from pypsa_app.backend.workdir.tree import write_app_text
from runner.sitetier import tier_root
from tests.support.agent_monitors import add_run, add_session
from tests.support.git import (
    checkout_state,
    clone_seeded,
    commits_on_top,
    git,
    history_ref_of,
    parents_of,
    user_commit,
)
from tests.support.hubstore import hub_bucket
from tests.support.settings import settings_override
from tests.support.turns import add_prompt, add_reply, own_paths
from tests.support.users import add_user, editor_access
from tests.support.waiting import fs_clock_past

if TYPE_CHECKING:
    from collections.abc import Iterator
    from datetime import datetime
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentMessage

FILES = {
    "Snakefile": "rule all:\n",
    "config.yaml": "scenario: base\n",
    "notes.md": "one\n",
    ".gitignore": "results/\n",
}


@pytest.fixture
def world(
    engine_db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Session, User, Project, Path]]:
    for _ in hub_bucket(monkeypatch):
        user = engine_db.scalars(sa.select(User)).one()
        user.email = "ada@example.org"
        project = Project(name="Study", workflow_sha="a" * 40)
        engine_db.add(project)
        engine_db.commit()
        wd = clone_seeded(project, tmp_path, FILES)
        yield engine_db, user, project, wd


def _upload(world, path: str, data: bytes, user: User | None = None) -> None:
    db, admin, project, _ = world
    upload_workdir_file(db, editor_access(project, user or admin), path, [data])


def test_an_upload_becomes_a_commit_by_its_uploader(world) -> None:
    _db, user, project, wd = world
    _upload(world, "config.yaml", b"scenario: high\n")

    sha = commit_pending(project.id, user_id=None)

    assert sha == git("rev-parse", "HEAD", cwd=wd)
    assert commits_on_top(wd, "%an <%ae>|%s") == [
        f"{user.username} <{user.username}@localhost>|Upload config.yaml"
    ]
    assert git("show", "HEAD:config.yaml", cwd=wd) == "scenario: high"


def test_two_users_writes_give_two_commits_and_drop_their_rows(world) -> None:
    db, user, project, wd = world
    bob = add_user(db, username="bob", email="bob@example.org")
    _upload(world, "config.yaml", b"scenario: high\n")
    write_workdir_file(db, editor_access(project, bob), "notes.md", "two\n")
    write_workdir_file(db, editor_access(project, bob), "new.md", "new\n")

    commit_pending(project.id, user_id=None)

    assert commits_on_top(wd, "%an <%ae>|%s") == [
        f"{user.username} <{user.username}@localhost>|Upload config.yaml",
        "bob <bob@localhost>|Edit 2 files",
    ]
    assert _written() == []
    # A change of type only, the upload is a link to the same content.
    assert git("diff", "--cached", "--name-only", cwd=wd) == ""
    assert git("show", "HEAD:config.yaml", cwd=wd) == "scenario: high"


def test_a_commit_carries_the_host_address_not_the_users_email(world) -> None:
    db, _user, project, wd = world
    settings_override(app={"base_url": "https://hub.example.org:8443/app"})
    bob = add_user(db, username="bob", email="bob@example.org")
    (wd / "config.yaml").write_text("scenario: high\n")

    commit_pending(project.id, user_id=bob.id)

    assert commits_on_top(wd, "%an <%ae>|%s") == [
        "bob <bob@hub.example.org>|Changes made outside the app"
    ]


def test_without_a_base_url_the_address_is_at_localhost() -> None:
    settings_override(mode="local", app={"base_url": None})

    assert user_identity(User(username="bob")).email == "bob@localhost"


def test_without_a_known_user_the_app_authors_the_commit(world) -> None:
    _db, _user, project, wd = world
    (wd / "config.yaml").write_text("scenario: high\n")

    commit_pending(project.id, user_id=None)

    assert commits_on_top(wd, "%an <%ae>|%s") == [
        "pypsa-app <pypsa-app@localhost>|Changes made outside the app"
    ]


def test_an_ignored_file_gives_no_commit(world) -> None:
    db, user, project, wd = world
    pin = git("rev-parse", "HEAD", cwd=wd)
    write_workdir_file(db, editor_access(project, user), "results/out.csv", "1\n")

    assert commit_pending(project.id, user_id=user.id) == pin
    assert commits_on_top(wd, "%an <%ae>|%s") == []
    assert _written() == []


def test_a_project_without_a_checkout_has_no_tip(world) -> None:
    db, user, _project, _wd = world
    empty = Project(name="empty")
    db.add(empty)
    db.commit()

    assert commit_pending(empty.id, user_id=user.id) is None


def _finished_run(
    db: Session, project: Project, user: User, completed_at: datetime | None = None
) -> None:
    add_run(
        db,
        project=project,
        configfile="config.yaml",
        user_id=user.id,
        started_at=project.created_at,
        completed_at=completed_at or utcnow() + timedelta(seconds=2),
    )


def _backdate(path: Path) -> None:
    """Date a file a minute back, as a copy that keeps the time of its source does."""
    earlier = time.time() - 60
    os.utime(path, (earlier, earlier))


def test_the_log_names_a_run_that_wrote_a_tracked_file(world) -> None:
    db, _user, project, wd = world
    bob = add_user(db, username="bob", email="bob@example.org")
    _finished_run(db, project, bob)
    (wd / "notes.md").write_text("from the run\n")

    commit_pending(project.id, user_id=None)

    assert commits_on_top(wd, "%an <%ae>|%s") == [
        "bob <bob@localhost>|Files written by run config.yaml"
    ]


def test_an_edit_after_a_run_ended_is_not_credited_to_the_run(world) -> None:
    db, user, project, wd = world
    bob = add_user(db, username="bob", email="bob@example.org")
    _finished_run(db, project, bob)
    (wd / "notes.md").write_text("from the run\n")
    (wd / "config.yaml").write_text("scenario: high\n")
    later = time.time() + 60
    os.utime(wd / "config.yaml", (later, later))

    commit_pending(project.id, user_id=user.id)

    assert commits_on_top(wd, "%an|%s") == [
        "bob|Files written by run config.yaml",
        f"{user.username}|Changes made outside the app",
    ]
    assert git("diff", "--name-only", "HEAD~1", "HEAD", cwd=wd) == "config.yaml"


def test_a_running_run_takes_what_changed_since_it_started(world) -> None:
    db, user, project, wd = world
    bob = add_user(db, username="bob", email="bob@example.org")
    (wd / "config.yaml").write_text("scenario: high\n")
    _backdate(wd / "config.yaml")
    add_run(
        db,
        project=project,
        status=RunStatus.RUNNING,
        exit_code=None,
        configfile="config.yaml",
        user_id=bob.id,
        started_at=utcnow() - timedelta(seconds=30),
    )
    (wd / "notes.md").write_text("from the run\n")

    commit_pending(project.id, user_id=user.id)

    assert commits_on_top(wd, "%an|%s") == [
        "bob|Files written by run config.yaml",
        f"{user.username}|Changes made outside the app",
    ]
    assert git("diff", "--name-only", "HEAD~1", "HEAD", cwd=wd) == "config.yaml"


def test_a_run_that_ended_before_the_project_is_not_credited(world) -> None:
    db, user, project, wd = world
    _finished_run(db, project, user, completed_at=utcnow() - timedelta(days=9000))
    (wd / "notes.md").write_text("later\n")

    commit_pending(project.id, user_id=user.id)

    assert commits_on_top(wd, "%s") == ["Changes made outside the app"]


def test_a_run_that_never_started_is_not_credited(world) -> None:
    db, user, project, wd = world
    add_run(
        db,
        project=project,
        status=RunStatus.CANCELLED,
        exit_code=None,
        configfile="config.yaml",
        user_id=user.id,
        completed_at=utcnow() + timedelta(seconds=2),
    )
    (wd / "notes.md").write_text("by hand\n")

    commit_pending(project.id, user_id=user.id)

    assert commits_on_top(wd, "%s") == ["Changes made outside the app"]


def _reply(
    db: Session,
    project: Project,
    user: User,
    changes: TurnChanges,
    *,
    status: MessageStatus = MessageStatus.STREAMING,
    text: str = "Done.",
) -> AgentMessage:
    settled = status != MessageStatus.STREAMING
    return add_reply(
        db,
        add_prompt(db, add_session(db, user, project)),
        changes,
        status=status,
        text=text,
        completed_at=utcnow() + timedelta(seconds=2) if settled else None,
    )


def test_a_turns_commit_is_the_assistants_with_its_trailers(world) -> None:
    db, user, project, wd = world
    bob = add_user(db, username="bob", email="bob@example.org")
    reply = _reply(
        db,
        project,
        user,
        own_paths("config.yaml"),
        text="Raised the CO2 price to the confidential value of 180",
    )
    (wd / "config.yaml").write_text("scenario: high\n")
    write_workdir_file(db, editor_access(project, bob), "notes.md", "bob\n")

    commit_pending(project.id, user_id=user.id, turn_id=reply.id)

    assert commits_on_top(wd, "%an <%ae>|%s") == [
        "PyPSA assistant <assistant@pypsa-app.invalid>|Edit config.yaml",
        "bob <bob@localhost>|Edit notes.md",
    ]
    trailers = git("log", "--format=%(trailers)", "HEAD~2..HEAD~1", cwd=wd)
    assert trailers.strip().splitlines() == [
        f"Session: {reply.session_id}",
        f"Turn: {reply.id}",
        f"Requested-by: {user.username} <{user.username}@localhost>",
    ]
    assert git("diff", "--name-only", "HEAD~2", "HEAD~1", cwd=wd) == "config.yaml"
    # One of bob's write, one of the commit pass.
    assert _requests() == 2


def test_an_interrupted_turns_edits_become_its_commit(world) -> None:
    db, user, project, wd = world
    reply = _reply(
        db,
        project,
        user,
        own_paths("config.yaml"),
        status=MessageStatus.INTERRUPTED,
    )
    (wd / "config.yaml").write_text("scenario: high\n")

    commit_pending(project.id, user_id=user.id)

    assert commits_on_top(wd, "%(trailers:key=Turn,valueonly,separator=)") == [
        str(reply.id)
    ]


@pytest.mark.parametrize("committed", [True, False], ids=["committed", "died"])
def test_a_settled_turn_takes_more_only_without_its_end_commit(
    world, *, committed: bool
) -> None:
    db, user, project, wd = world
    reply = _reply(db, project, user, own_paths("config.yaml"))
    (wd / "config.yaml").write_text("scenario: high\n")
    commit_pending(project.id, user_id=user.id)
    reply.status = MessageStatus.INTERRUPTED
    reply.turn_changes = {**reply.turn_changes, "committed": committed}
    reply.completed_at = utcnow() + timedelta(seconds=2)
    db.commit()
    (wd / "config.yaml").write_text("scenario: low\n")

    commit_pending(project.id, user_id=user.id)

    assert commits_on_top(wd, "%an")[-1] == (
        user.username if committed else "PyPSA assistant"
    )


def test_the_writing_turn_takes_what_no_record_lists(world) -> None:
    db, user, project, wd = world
    reply = _reply(db, project, user, TurnChanges(writing=True))
    bob = add_user(db, username="bob", email="bob@example.org")
    _upload(world, "notes.md", b"bob's\n", bob)
    access = editor_access(project, user)
    write_workdir_file(db, access, "new.md", "new\n", turn_id=reply.id)
    (wd / "config.yaml").write_text("scenario: high\n")

    commit_pending(project.id, user_id=user.id)

    # What a user wrote through the app meanwhile is not the turn's.
    assert commits_on_top(wd, "%an|%s") == [
        "PyPSA assistant|Edit 2 files",
        "bob|Upload notes.md",
    ]
    assert git("diff", "--name-only", "HEAD", "HEAD~1", cwd=wd) == "notes.md"


@pytest.mark.parametrize("turn_last", [True, False], ids=["turn", "user"])
def test_the_last_to_change_a_file_during_a_turn_takes_it(
    world, *, turn_last: bool
) -> None:
    db, user, project, wd = world
    changes = own_paths("config.yaml")
    reply = _reply(db, project, user, changes)
    _upload(world, "config.yaml", b"scenario: user\n")
    if turn_last:
        # The upload is a read-only link into the store.
        (wd / "config.yaml").unlink()
        (wd / "config.yaml").write_text("scenario: agent\n")
        changes.note_paths(["config.yaml"])
        reply.turn_changes = changes.to_record()
        db.commit()

    commit_pending(project.id, user_id=None, turn_id=reply.id)

    by_user = f"{user.username}|Upload config.yaml"
    expected = "PyPSA assistant|Edit config.yaml" if turn_last else by_user
    assert commits_on_top(wd, "%an|%s") == [expected]


def test_an_upload_during_the_reading_of_the_files_stays_its_uploaders(world) -> None:
    db, user, project, wd = world
    _reply(db, project, user, TurnChanges(writing=True))
    bob = add_user(db, username="bob", email="bob@example.org")
    _upload(world, "config.yaml", b"scenario: high\n")
    # The pass reads the rows, gives its connection back and then reads the files.
    steps = ["rows", "upload"]

    def see_rows(_conn, _cursor, statement: str, *_: object) -> None:
        if "FROM workdir_writes" in statement and "ORDER BY" in statement:
            steps[:] = steps[-1:]

    def upload(*_: object) -> None:
        if steps == ["upload"]:
            steps.clear()
            _upload(world, "notes.md", b"bob\n", bob)

    engine = get_engine()
    sa.event.listen(engine, "before_cursor_execute", see_rows)
    sa.event.listen(engine, "checkin", upload)  # codespell:ignore checkin
    try:
        commit_pending(project.id, user_id=user.id)
    finally:
        sa.event.remove(engine, "before_cursor_execute", see_rows)
        sa.event.remove(engine, "checkin", upload)  # codespell:ignore checkin

    assert steps == []
    assert commits_on_top(wd, "%an|%s") == [
        f"{user.username}|Upload config.yaml",
        "bob|Upload notes.md",
    ]
    assert _written() == ["notes.md"]


def test_an_untracked_turn_takes_the_unexplained_changes(world) -> None:
    db, user, project, wd = world
    bob = add_user(db, username="bob", email="bob@example.org")
    reply = _reply(db, project, user, TurnChanges(untracked=True))
    _finished_run(db, project, user)
    write_workdir_file(db, editor_access(project, bob), "new.md", "new\n")
    (wd / "config.yaml").write_text("scenario: high\n")

    commit_pending(project.id, user_id=user.id, turn_id=reply.id)

    assert commits_on_top(wd, "%an|%s") == [
        "PyPSA assistant|Edit config.yaml",
        "bob|Edit new.md",
    ]


def test_two_parallel_calls_give_one_commit(world) -> None:
    _db, user, project, wd = world
    (wd / "config.yaml").write_text("scenario: high\n")
    # Read here: the fixture's session expired both rows, and threads cannot share it.
    project_id, user_id = project.id, user.id

    with ThreadPoolExecutor(2) as pool:
        tips = list(
            pool.map(lambda _: commit_pending(project_id, user_id=user_id), range(2))
        )

    assert len(commits_on_top(wd, "%an <%ae>|%s")) == 1
    assert tips == [git("rev-parse", "HEAD", cwd=wd)] * 2


@pytest.mark.parametrize(
    ("step", "waits"), [("walk", True), ("upload_blob", False)], ids=["read", "upload"]
)
def test_a_commit_waits_for_a_publish_to_read_but_not_to_upload(
    world, monkeypatch: pytest.MonkeyPatch, step: str, *, waits: bool
) -> None:
    _db, user, project, wd = world
    (wd / "config.yaml").write_text("scenario: high\n")
    publishing = sys.modules["runner.plugin.pypsa_app_snapshot._publish"]
    real = getattr(publishing, step)
    commits: list[Future[str | None]] = []

    with ThreadPoolExecutor(1) as pool:

        def commit_meanwhile(*args: object, **kwargs: object) -> object:
            if not commits:
                commits.append(pool.submit(commit_pending, project.id, user_id=user.id))
                done, _ = wait(commits, timeout=1 if waits else 20)
                assert bool(done) is not waits
            return real(*args, **kwargs)

        monkeypatch.setattr(publishing, step, commit_meanwhile)
        publish_project(project.id)

    assert commits[0].result() == git("rev-parse", "HEAD", cwd=wd)
    assert len(commits_on_top(wd)) == 1


def test_a_commit_does_not_wait_for_a_rebuild_to_download_and_holds_it(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    _db, user, project, wd = world
    (wd / "results").mkdir()
    (wd / "results" / "out.csv").write_text("1\n")
    version = publish_project(project.id).version
    # Behind the snapshot, with a blob that only the bucket has.
    _write_marker(wd, version - 1)
    (wd / "results" / "out.csv").unlink()
    shutil.rmtree(tier_root(str(store_dir())), ignore_errors=True)
    (wd / "config.yaml").write_text("scenario: high\n")
    store_bucket = bucket()
    real = store_bucket.download
    commits: list[Future[str | None]] = []

    with ThreadPoolExecutor(1) as pool:

        def commit_meanwhile(*args: object) -> None:
            if not commits:
                commits.append(pool.submit(commit_pending, project.id, user_id=user.id))
                done, _ = wait(commits, timeout=20)
                assert done
            real(*args)

        monkeypatch.setattr(store_bucket, "download", commit_meanwhile)
        assert ensure_current(project.id) is None

    assert commits[0].result() == git("rev-parse", "HEAD", cwd=wd)
    assert (wd / "config.yaml").read_text() == "scenario: high\n"


def test_an_interrupted_turn_committed_at_once_takes_no_later_upload(world) -> None:
    db, user, project, wd = world
    reply = _reply(db, project, user, own_paths("config.yaml"))
    (wd / "config.yaml").write_text("scenario: high\n")
    reply.status, reply.completed_at = MessageStatus.INTERRUPTED, utcnow()
    db.commit()
    commit_pending(project.id, user_id=user.id)

    _upload(world, "config.yaml", b"scenario: low\n")
    commit_pending(project.id, user_id=None)

    assert commits_on_top(wd, "%an|%s")[-1] == f"{user.username}|Upload config.yaml"


def test_a_run_committed_at_once_is_not_credited_again(world) -> None:
    db, user, project, wd = world
    _finished_run(db, project, user, completed_at=utcnow())
    (wd / "notes.md").write_text("from the run\n")
    commit_pending(project.id, user_id=user.id)

    (wd / "notes.md").write_text("later\n")
    # Older than the run's end, so only the last pass tells it from the run's files.
    _backdate(wd / "notes.md")
    commit_pending(project.id, user_id=user.id)

    assert commits_on_top(wd, "%s")[-1] == "Changes made outside the app"


def test_a_run_that_left_nothing_is_not_credited_with_a_later_edit(world) -> None:
    db, user, project, wd = world
    _finished_run(db, project, user, completed_at=utcnow())
    commit_pending(project.id, user_id=user.id)

    (wd / "notes.md").write_text("later\n")
    # Older than the run's end, so only the last pass tells it from the run's files.
    _backdate(wd / "notes.md")
    commit_pending(project.id, user_id=user.id)

    assert commits_on_top(wd, "%s") == ["Changes made outside the app"]


def test_a_dead_turn_whose_edits_were_committed_takes_no_later_upload(world) -> None:
    db, user, project, wd = world
    reply = _reply(db, project, user, own_paths("config.yaml"))
    (wd / "config.yaml").write_text("scenario: high\n")
    # As a run dispatch does in the middle of the turn.
    commit_pending(project.id, user_id=user.id, turn_id=reply.id)
    reply.status, reply.completed_at = MessageStatus.INTERRUPTED, utcnow()
    db.commit()
    commit_pending(project.id, user_id=user.id)

    _upload(world, "config.yaml", b"scenario: low\n")
    commit_pending(project.id, user_id=None)

    assert commits_on_top(wd, "%an|%s")[-1] == f"{user.username}|Upload config.yaml"


def test_a_rebuild_that_stopped_halfway_is_finished_and_never_committed(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, user, project, wd = world
    publish_project(project.id)
    shutil.rmtree(wd)

    def fail(_src: Path, dst: Path) -> None:
        dst.write_text("cut")
        msg = "disk full"
        raise OSError(msg)

    with monkeypatch.context() as patch:
        # The files come after git's HEAD.
        patch.setattr(shutil, "copyfile", fail)
        with pytest.raises(OSError, match="disk full"):
            ensure_current(project.id)
    head = git("rev-parse", "HEAD", cwd=wd)
    assert not (wd / "config.yaml").exists()

    with pytest.raises(UnavailableError, match="not restored yet"):
        commit_pending(project.id, user_id=user.id)
    # An edit meanwhile stays, and its publish request does not hold the rebuild.
    write_workdir_file(db, editor_access(project, user), "notes.md", "two\n")
    ensure_current(project.id)
    commit_pending(project.id, user_id=user.id)

    assert (wd / "config.yaml").read_text() == "scenario: base\n"
    assert git("rev-parse", "HEAD~1", cwd=wd) == head
    assert git("diff", "--name-status", "HEAD~1", "HEAD", cwd=wd) == "M\tnotes.md"


@pytest.mark.parametrize(
    "target",
    ["/opt/shared/costs.csv", "{wd}/config.yaml", "sub/../../config.yaml"],
    ids=["outside", "absolute", "climbing"],
)
def test_a_link_that_a_rebuild_cannot_restore_as_committed_is_no_change(
    world, target: str
) -> None:
    _db, user, project, wd = world
    (wd / "cfg" / "sub").mkdir(parents=True)
    (wd / "cfg" / "sub" / "keep.txt").write_text("k")
    link = wd / "cfg" / "alias.yaml"
    link.symlink_to(target.format(wd=wd))
    first = commit_pending(project.id, user_id=user.id)
    assert "cfg/alias.yaml" in git("ls-tree", "-r", "--name-only", "HEAD", cwd=wd)
    publish_project(project.id)
    shutil.rmtree(wd)
    ensure_current(project.id)

    assert commit_pending(project.id, user_id=user.id) == first

    # What the user does there afterwards is one.
    link.unlink(missing_ok=True)
    link.symlink_to("sub/keep.txt")
    commit_pending(project.id, user_id=user.id)
    changed = git("diff", "--name-status", first, "HEAD", cwd=wd)
    assert changed == "M\tcfg/alias.yaml"


def test_a_pass_that_died_after_its_commits_leaves_them_single(world) -> None:
    db, user, project, wd = world
    _upload(world, "config.yaml", b"scenario: high\n")

    def die(_conn, _cursor, statement: str, *_: object) -> None:
        if statement.startswith("DELETE FROM workdir_writes"):
            msg = "died"
            raise OSError(msg)

    sa.event.listen(get_engine(), "before_cursor_execute", die)
    try:
        with pytest.raises(OSError, match="died"):
            commit_pending(project.id, user_id=None)
    finally:
        sa.event.remove(get_engine(), "before_cursor_execute", die)
    write_workdir_file(db, editor_access(project, user), "notes.md", "two\n")

    commit_pending(project.id, user_id=None)

    assert commits_on_top(wd, "%s") == ["Upload config.yaml", "Edit notes.md"]
    assert _written() == []


def _requests() -> int:
    with new_session() as other:
        return len(other.scalars(sa.select(StorePublishRequest)).all())


def _written() -> list[str]:
    with new_session() as other:
        return list(other.scalars(sa.select(WorkdirWrite.path)))


def test_a_run_commit_holds_its_files_alone_and_asks_for_a_publish(world) -> None:
    db, user, project, wd = world
    (wd / "notes.md").write_text("two\n")
    run_id = uuid.uuid4()

    sha = commit_run(
        project.id,
        user_id=user.id,
        run_id=run_id,
        name="base",
        files={f"runs/{run_id}/record.yaml": "id: x\n"},
    )

    assert sha == git("rev-parse", "HEAD", cwd=wd)
    assert commits_on_top(wd, "%an <%ae>|%s") == [
        f"{user.username} <{user.username}@localhost>|Run base"
    ]
    assert git("status", "--porcelain", cwd=wd) == "M notes.md"
    request = db.scalars(sa.select(StorePublishRequest)).one()
    assert (request.cause, request.run_id) == ("write", None)


def test_a_temp_file_a_crash_left_enters_no_commit(
    world, monkeypatch: pytest.MonkeyPatch
) -> None:
    _db, _user, project, wd = world

    def crash(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.EIO, "crash")

    folder = f"runs/{uuid.uuid4()}"
    with monkeypatch.context() as patched:
        patched.setattr(os, "rename", crash)
        patched.setattr(os, "unlink", crash)
        with pytest.raises(OSError, match="crash"):
            write_app_text(project, f"{folder}/config.yaml", "a: 1\n")
        with pytest.raises(OSError, match="crash"):
            write_app_text(project, "settings.yaml", "a: 1\n")
    (wd / "notes.md").write_text("two\n")

    commit_pending(project.id, user_id=None)

    assert len(list(wd.glob(".script-*"))) == 1
    assert len(list((wd / folder).iterdir())) == 1
    changed = git("show", "--name-only", "--format=", "HEAD", cwd=wd).split()
    assert changed == ["notes.md"]


@pytest.fixture
def mine(
    engine_db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Session, User, Project, Path]]:
    """A registered folder the app has seen once."""
    for _ in hub_bucket(monkeypatch):
        user = engine_db.scalars(sa.select(User)).one()
        project = Project(name="Mine", path=str(tmp_path / "mine"))
        project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
        engine_db.add(project)
        engine_db.commit()
        wd = clone_seeded(project, tmp_path, FILES)
        commit_pending(project.id, user_id=user.id)
        yield engine_db, user, project, wd


def _app_log(wd: Path, project: Project, fmt: str = "%an|%s") -> list[str]:
    """The commits of the app's ref that the user's HEAD lacks, oldest first."""
    ref = history_ref_of(project.id)
    args = ("log", "--reverse", "--first-parent", f"--format={fmt}")
    return git(*args, f"HEAD..{ref}", cwd=wd).splitlines()


def _refs(wd: Path) -> str:
    return git("for-each-ref", "refs/heads", cwd=wd)


def test_the_commit_after_a_users_commit_has_it_as_second_parent(mine) -> None:
    _db, user, project, wd = mine
    base = git("rev-parse", "HEAD", cwd=wd)
    (wd / "notes.md").write_text("mine\n")
    theirs = user_commit(wd)
    (wd / "config.yaml").write_text("uncommitted\n")

    tip = commit_pending(project.id, user_id=user.id)

    assert tip is not None
    assert parents_of(wd, f"{tip}^") == [base, theirs]
    assert _app_log(wd, project, "%an|%s") == [
        f"{user.username}|Outside change",
        f"{user.username}|Changes made outside the app",
    ]


def test_a_commit_of_recorded_files_alone_is_still_seen(mine) -> None:
    db, user, project, wd = mine
    upload_workdir_file(db, editor_access(project, user), "new.md", [b"new\n"])
    commit_pending(project.id, user_id=user.id)
    theirs = user_commit(wd)

    tip = commit_pending(project.id, user_id=user.id)

    assert tip is not None
    assert parents_of(wd, tip)[1] == theirs


def test_a_branch_switch_leaves_the_checkout_as_the_user_left_it(mine) -> None:
    _db, user, project, wd = mine
    git("switch", "-c", "other", cwd=wd)
    (wd / "config.yaml").write_text("other\n")
    (wd / "notes.md").unlink()
    user_commit(wd)
    git("switch", "main", cwd=wd)
    commit_pending(project.id, user_id=user.id)
    git("switch", "other", cwd=wd)
    (wd / "Snakefile").write_text("uncommitted\n")
    before = checkout_state(wd), _refs(wd), _files(wd)

    commit_pending(project.id, user_id=user.id)

    assert (checkout_state(wd), _refs(wd), _files(wd)) == before
    assert _app_log(wd, project, "%s")[-2:] == [
        "Outside change",
        "Changes made outside the app",
    ]
    ref = history_ref_of(project.id)
    assert git("diff", "--name-only", f"{ref}^", ref, cwd=wd) == "Snakefile"
    assert git("diff", "--name-only", "HEAD", f"{ref}^", cwd=wd) == ""


def _files(wd: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(wd)): path.read_bytes()
        for path in wd.rglob("*")
        if path.is_file() and ".git" not in path.relative_to(wd).parts
    }


def test_a_file_the_assistant_wrote_and_the_user_committed_stays_the_turns(
    mine,
) -> None:
    db, user, project, wd = mine
    reply = _reply(db, project, user, TurnChanges())
    write_workdir_file(
        db,
        editor_access(project, user),
        "config.yaml",
        "by the turn\n",
        turn_id=reply.id,
    )
    theirs = user_commit(wd)

    commit_pending(project.id, user_id=user.id, turn_id=reply.id)

    assert _app_log(wd, project, "%an|%s")[-1] == "PyPSA assistant|Edit config.yaml"
    ref = history_ref_of(project.id)
    assert parents_of(wd, f"{ref}^")[1] == theirs
    assert git("diff", "--name-only", f"{ref}^^", f"{ref}^", cwd=wd) == ""


@pytest.mark.parametrize("status", [MessageStatus.STREAMING, MessageStatus.ERROR])
def test_a_file_a_command_changed_and_the_user_committed_stays_the_turns(
    mine, status: MessageStatus
) -> None:
    db, user, project, wd = mine
    (wd / "config.yaml").write_text("by a command\n")
    reply = _reply(db, project, user, own_paths("config.yaml"), status=status)
    user_commit(wd)

    commit_pending(project.id, user_id=user.id)

    ref = history_ref_of(project.id)
    assert _app_log(wd, project, "%an|%s")[-1] == "PyPSA assistant|Edit config.yaml"
    assert git("log", "-1", "--format=%B", ref, cwd=wd).count(str(reply.id)) == 1


def test_a_turn_already_committed_keeps_no_claim_on_the_users_commit(mine) -> None:
    db, user, project, wd = mine
    changes = own_paths("config.yaml")
    reply = _reply(db, project, user, changes, status=MessageStatus.COMPLETE)
    reply.turn_changes = {**reply.turn_changes, "committed": True}
    db.commit()
    (wd / "config.yaml").write_text("mine\n")
    user_commit(wd)

    commit_pending(project.id, user_id=user.id)

    assert _app_log(wd, project, "%an|%s") == [f"{user.username}|Outside change"]


@pytest.mark.parametrize("move", ["amend", "detach", "reset"])
def test_a_rewritten_or_detached_head_is_an_outside_change(mine, move: str) -> None:
    _db, user, project, wd = mine
    (wd / "notes.md").write_text("two\n")
    user_commit(wd)
    commit_pending(project.id, user_id=user.id)
    if move == "amend":
        (wd / "notes.md").write_text("amended\n")
        git("commit", "-a", "--amend", "-m", "again", cwd=wd)
    elif move == "detach":
        git("switch", "--detach", "HEAD~1", cwd=wd)
    else:
        git("reset", "--hard", "HEAD~1", cwd=wd)
    head = git("rev-parse", "HEAD", cwd=wd)

    tip = commit_pending(project.id, user_id=user.id)

    assert tip is not None
    assert parents_of(wd, tip)[1] == head
    assert git("diff", "--name-only", "HEAD", tip, cwd=wd) == ""


def test_two_parallel_calls_write_one_outside_commit(mine) -> None:
    _db, user, project, wd = mine
    git("commit", "--allow-empty", "-m", "mine", cwd=wd)
    project_id, user_id = project.id, user.id

    with ThreadPoolExecutor(2) as pool:
        tips = list(
            pool.map(lambda _: commit_pending(project_id, user_id=user_id), range(2))
        )

    assert _app_log(wd, project, "%s") == ["Outside change"]
    assert tips[0] == tips[1]


@pytest.mark.parametrize(
    ("claim", "settled"),
    [("turn", "pass"), ("turn", "commit"), ("write", "commit"), ("write", "force")],
)
def test_a_claimed_file_that_a_switch_replaced_is_the_outside_change(
    mine, tmp_path: Path, claim: str, settled: str
) -> None:
    db, user, project, wd = mine
    git("switch", "-c", "other", cwd=wd)
    (wd / "config.yaml").write_text("other branch\n")
    user_commit(wd)
    git("switch", "main", cwd=wd)
    if claim == "turn":
        (wd / "config.yaml").write_text("by a command\n")
        _reply(db, project, user, own_paths("config.yaml"))
    else:
        access = editor_access(project, user)
        write_workdir_file(db, access, "config.yaml", "by the app\n")
    if settled == "pass":
        commit_pending(project.id, user_id=user.id)
    elif settled == "commit":
        user_commit(wd)
    # Linux dates files by a clock up to 10 ms behind the one that dates the claim.
    fs_clock_past(time.time_ns(), tmp_path / "probe")
    git("switch", "--force", "other", cwd=wd)

    commit_pending(project.id, user_id=user.id)

    assert _app_log(wd, project)[-1] == f"{user.username}|Outside change"
    assert git("diff", "--name-only", "HEAD", history_ref_of(project.id), cwd=wd) == ""
