"""Undoing the last turn, so its reports, runs and workflow files go back."""

from __future__ import annotations

import subprocess
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import event, select

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import ConflictError, ErrorCode, UnprocessableError
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.jobs.queue import claim_job
from pypsa_app.backend.models import (
    AgentMessage,
    MessageStatus,
    Project,
    Report,
    Run,
    RunStatus,
    StorePublishRequest,
)
from pypsa_app.backend.models.base import utcnow
from pypsa_app.backend.schemas.agent import (
    AgentMessageParts,
    ChangeCardPart,
    ChangedFileEntry,
)
from pypsa_app.backend.services.assistant.turn_changes import TurnChanges
from pypsa_app.backend.services.assistant.turn_sink import (
    snapshot_turn,
    snapshot_turn_base,
)
from pypsa_app.backend.services.assistant.turn_undo import undo_turn
from pypsa_app.backend.workdir.git import (
    diff_summary,
    head_sha_at,
    restore_paths,
    snapshot_tree,
)
from tests.support.agent_monitors import add_run, add_session
from tests.support.git import clone_seeded
from tests.support.settings import settings_override
from tests.support.turns import add_prompt, add_reply
from tests.support.users import add_project, admin_user, editor_access

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import ORMExecuteState, Session


class _Chat:
    """A session with one prompt, whose replies carry a turn record."""

    def __init__(self, db: Session) -> None:
        self.db = db
        user = admin_user(db)
        self.project = add_project(db, user)
        self.access = editor_access(self.project)
        self.session = add_session(db, user, self.project)
        self.prompt = add_prompt(db, self.session)

    def reply(
        self,
        changes: TurnChanges | None,
        *,
        trees: tuple[str, str] | None = None,
        files: list[ChangedFileEntry] | None = None,
        status: MessageStatus = MessageStatus.COMPLETE,
        restorable: bool = True,
    ) -> AgentMessage:
        return add_reply(
            self.db,
            self.prompt,
            changes,
            trees=trees,
            files=files,
            status=status,
            restorable=restorable,
        )

    def report(self, markdown: str = "") -> Report:
        report = Report(project_id=self.project.id, name="R", slug=uuid.uuid4().hex)
        report.markdown = markdown
        self.db.add(report)
        self.db.commit()
        return report

    def run(self, status: RunStatus) -> Run:
        return add_run(self.db, project=self.project, status=status, exit_code=None)


@pytest.fixture
def chat(engine_db: Session) -> _Chat:
    return _Chat(engine_db)


def _own(*paths: str) -> TurnChanges:
    """A record whose tool calls changed ``paths``."""
    changes = TurnChanges()
    changes.note_paths(paths)
    return changes


def _card(row: AgentMessage) -> ChangeCardPart:
    parts = AgentMessageParts.model_validate(row.parts).parts
    return next(p for p in parts if isinstance(p, ChangeCardPart))


def test_undo_deletes_the_reports_the_turn_created(chat: _Chat) -> None:
    made = chat.report("fresh")
    gone = chat.report("already deleted")
    gone_id = gone.id
    changes = TurnChanges()
    changes.note_report_created(made.id)
    changes.note_report_created(gone_id)
    row = chat.reply(changes)
    chat.db.delete(gone)
    chat.db.commit()
    made_id = made.id

    undo_turn(chat.db, chat.access, chat.session.id, row.id)

    assert chat.db.get(Report, made_id) is None


def test_undo_restores_edited_text_and_skips_a_deleted_report(chat: _Chat) -> None:
    edited = chat.report("agent text")
    edited_id = edited.id
    before = edited.updated_at
    gone = chat.report("x")
    gone_id = gone.id
    changes = TurnChanges()
    changes.note_report_edited(edited_id, "pre-turn text")
    changes.note_report_edited(gone_id, "lost")
    row = chat.reply(changes)
    chat.db.delete(gone)
    chat.db.commit()

    undo_turn(chat.db, chat.access, chat.session.id, row.id)

    chat.db.expire_all()
    restored = chat.db.get(Report, edited_id)
    assert restored.markdown == "pre-turn text"
    assert restored.updated_at > before


def test_undo_keeps_the_reports_saved_after_the_turn(chat: _Chat) -> None:
    edited = chat.report("agent text")
    made = chat.report("agent report")
    changes = TurnChanges()
    changes.note_report_created(made.id)
    changes.note_report_edited(edited.id, "pre-turn text")
    row = chat.reply(changes)
    row.completed_at = utcnow()
    chat.db.commit()
    # The user saves both reports after the turn settled.
    for report in (edited, made):
        report.markdown = "user text"
        report.updated_at = utcnow() + timedelta(seconds=1)
    chat.db.commit()
    ids = {edited.id, made.id}

    undone = undo_turn(chat.db, chat.access, chat.session.id, row.id).undone

    chat.db.expire_all()
    assert set(undone.kept_reports) == ids
    assert [chat.db.get(Report, i).markdown for i in ids] == ["user text"] * 2


def test_undo_keeps_the_reports_the_user_saved_while_the_turn_ran(
    chat: _Chat,
) -> None:
    edited = chat.report("pre-turn text")
    made = chat.report("")
    changes = TurnChanges()
    changes.note_report_created(made.id)
    changes.note_report_written(made.id, "")
    changes.note_report_edited(edited.id, "pre-turn text")
    changes.note_report_written(edited.id, "agent text")
    # The user saves both reports after the agent's last write, mid-turn.
    for report in (edited, made):
        report.markdown = "user text"
    chat.db.commit()
    row = chat.reply(changes)
    row.completed_at = utcnow() + timedelta(seconds=1)
    chat.db.commit()
    ids = {edited.id, made.id}

    undone = undo_turn(chat.db, chat.access, chat.session.id, row.id).undone

    chat.db.expire_all()
    assert set(undone.kept_reports) == ids
    assert [chat.db.get(Report, i).markdown for i in ids] == ["user text"] * 2


def test_undo_reverts_a_report_the_agent_wrote_last(chat: _Chat) -> None:
    edited = chat.report("agent text")
    edited_id = edited.id
    changes = TurnChanges()
    changes.note_report_edited(edited_id, "pre-turn text")
    changes.note_report_written(edited_id, "agent text")
    row = chat.reply(changes)
    row.completed_at = utcnow() + timedelta(seconds=1)
    chat.db.commit()

    undone = undo_turn(chat.db, chat.access, chat.session.id, row.id).undone

    chat.db.expire_all()
    assert undone.kept_reports == []
    assert chat.db.get(Report, edited_id).markdown == "pre-turn text"


def test_undo_cancels_an_active_run_keeps_its_row_and_leaves_finished_work(
    chat: _Chat,
) -> None:
    running = chat.run(RunStatus.RUNNING)
    finished = chat.run(RunStatus.COMPLETED)
    running_id, finished_id = running.id, finished.id
    changes = TurnChanges()
    changes.note_run(running_id)
    changes.note_run(finished_id)
    changes.note_study("lock_scope")
    row = chat.reply(changes)

    undone = undo_turn(chat.db, chat.access, chat.session.id, row.id).undone

    assert undone.stopped_runs == [running_id]
    assert undone.kept_runs == [finished_id]
    assert undone.study_steps == ["lock_scope"]
    chat.db.expire_all()
    assert chat.db.get(Run, running_id).status == RunStatus.CANCELLED
    assert chat.db.get(Run, finished_id).status == RunStatus.COMPLETED


def _edited_workdir(
    chat: _Chat,
    tmp_path: Path,
    changes: TurnChanges | None = None,
    *,
    restorable: bool = True,
) -> tuple[Path, AgentMessage]:
    """A cloned workdir the agent edited, and the settled reply whose card holds it."""
    settings_override(mode="server", app={"projects_root": str(tmp_path / "projects")})
    project: Project = chat.project
    project.workflow_sha = "a" * 40
    chat.db.commit()
    wd = clone_seeded(
        project, tmp_path, {"config.yaml": "scenario: base\n", "notes.md": "mine\n"}
    )
    from_tree = snapshot_tree(project)
    (wd / "config.yaml").write_text("scenario: agent\n")
    (wd / "added.txt").write_text("new\n")
    to_tree = snapshot_tree(project)
    files = [
        ChangedFileEntry(
            path=f.path, status=f.status, additions=f.additions, deletions=f.deletions
        )
        for f in diff_summary(project, from_tree, to_tree)
    ]
    row = chat.reply(
        changes or TurnChanges(),
        trees=(from_tree, to_tree),
        files=files,
        restorable=restorable,
    )
    return wd, row


def test_undo_keeps_the_files_of_a_card_not_based_on_the_turns_start(
    chat: _Chat, tmp_path: Path
) -> None:
    wd, row = _edited_workdir(chat, tmp_path, restorable=False)

    undone = undo_turn(chat.db, chat.access, chat.session.id, row.id).undone

    # Its base may hold the user's earlier edits, so restoring it would revert them.
    assert (undone.restored_files, undone.kept_files) == (
        0,
        ["added.txt", "config.yaml"],
    )
    assert (wd / "config.yaml").read_text() == "scenario: agent\n"
    assert (wd / "added.txt").exists()


def test_only_a_card_diffed_from_the_turns_start_restores_files(
    chat: _Chat, tmp_path: Path
) -> None:
    project: Project = chat.project
    project.workflow_sha = "a" * 40
    chat.db.commit()
    wd = clone_seeded(project, tmp_path, {"config.yaml": "scenario: base\n"})
    project.workflow_sha = head_sha_at(wd)
    chat.db.commit()
    based = chat.reply(_own("config.yaml"))
    snapshot_turn_base(project.id, based.id)
    (wd / "config.yaml").write_text("scenario: agent\n")
    assert snapshot_turn(chat.db, chat.session.id, based.id).restorable
    based.active = False
    chat.db.commit()
    # A regenerated reply whose own start snapshot failed.
    unbased = chat.reply(_own("config.yaml"))
    (wd / "config.yaml").write_text("scenario: again\n")

    assert not snapshot_turn(chat.db, chat.session.id, unbased.id).restorable


def test_undo_keeps_a_file_the_user_edited_after_the_turn(
    chat: _Chat, tmp_path: Path
) -> None:
    wd, row = _edited_workdir(chat, tmp_path)
    (wd / "config.yaml").write_text("scenario: user\n")

    undone = undo_turn(chat.db, chat.access, chat.session.id, row.id).undone

    assert (undone.restored_files, undone.kept_files) == (1, ["config.yaml"])
    assert (wd / "config.yaml").read_text() == "scenario: user\n"
    assert not (wd / "added.txt").exists()


def test_undo_restores_the_changed_files_and_leaves_a_user_edit(
    chat: _Chat, tmp_path: Path
) -> None:
    wd, row = _edited_workdir(chat, tmp_path)
    (wd / "notes.md").write_text("user edit\n")

    undone = undo_turn(chat.db, chat.access, chat.session.id, row.id).undone

    assert undone.restored_files == 2
    assert (wd / "config.yaml").read_text() == "scenario: base\n"
    assert not (wd / "added.txt").exists()
    assert (wd / "notes.md").read_text() == "user edit\n"


def test_undo_that_restores_files_requests_a_publish(
    chat: _Chat, tmp_path: Path
) -> None:
    _, row = _edited_workdir(chat, tmp_path)
    row_id = row.id

    undo_turn(chat.db, chat.access, chat.session.id, row_id)

    chat.db.expire_all()
    [request] = chat.db.scalars(select(StorePublishRequest)).all()
    assert (request.project_id, request.cause, request.message_id) == (
        chat.project.id,
        "write",
        row_id,
    )


def test_undo_with_a_held_run_and_changed_files_is_refused_untouched(
    chat: _Chat, tmp_path: Path
) -> None:
    made = chat.report("fresh")
    edited = chat.report("agent text")
    made_id, edited_id = made.id, edited.id
    run_id = chat.run(RunStatus.RUNNING).id
    queue.enqueue(chat.db, "run", run_id, group_key=f"project:{chat.project.id}")
    chat.db.commit()
    with new_session() as claimer:
        assert claim_job(claimer, kinds=("run",), claimed_by=uuid.uuid4()) is not None
    changes = TurnChanges()
    changes.note_report_created(made_id)
    changes.note_report_edited(edited_id, "pre-turn text")
    changes.note_run(run_id)
    wd, row = _edited_workdir(chat, tmp_path, changes)
    row_id = row.id

    with pytest.raises(ConflictError) as refused:
        undo_turn(chat.db, chat.access, chat.session.id, row_id)

    # The client keeps the turn's undo for a retry on this code.
    assert refused.value.code == ErrorCode.RUN_IN_PROGRESS
    chat.db.expire_all()
    assert chat.db.get(Report, made_id) is not None
    assert chat.db.get(Report, edited_id).markdown == "agent text"
    assert (wd / "config.yaml").read_text() == "scenario: agent\n"
    assert (wd / "added.txt").exists()
    assert chat.db.get(AgentMessage, row_id).turn_changes.get("undone") is None
    assert queue.open_job(chat.db, "run", run_id).cancel_requested is True

    with new_session() as worker:
        settled = worker.get(Run, run_id)
        settled.status = RunStatus.CANCELLED
        worker.commit()

    undone = undo_turn(chat.db, chat.access, chat.session.id, row_id).undone

    assert undone.restored_files == 2
    # The refused attempt stopped the run, so the retry does not call it kept.
    assert (undone.stopped_runs, undone.kept_runs) == ([run_id], [])
    chat.db.expire_all()
    assert chat.db.get(Report, made_id) is None
    assert chat.db.get(Report, edited_id).markdown == "pre-turn text"
    assert (wd / "config.yaml").read_text() == "scenario: base\n"


def test_undo_of_a_reaped_turn_lists_its_edited_files_as_kept(chat: _Chat) -> None:
    edited = chat.report("agent text")
    changes = _own("config.yaml", "added.txt")
    changes.note_report_edited(edited.id, "pre-turn text")
    # A reaped turn settles its live card, which never diffed the files.
    row = chat.reply(changes, status=MessageStatus.INTERRUPTED)

    undone = undo_turn(chat.db, chat.access, chat.session.id, row.id).undone

    assert (undone.restored_files, undone.kept_files) == (
        0,
        ["added.txt", "config.yaml"],
    )


def test_undo_writes_undone_into_the_card_and_the_record(chat: _Chat) -> None:
    changes = TurnChanges()
    changes.note_study("lock_scope")
    row = chat.reply(changes)

    undo_turn(chat.db, chat.access, chat.session.id, row.id)

    chat.db.expire_all()
    stored = chat.db.get(AgentMessage, row.id)
    assert _card(stored).undone.study_steps == ["lock_scope"]
    assert stored.turn_changes["undone"]["study_steps"] == ["lock_scope"]
    assert TurnChanges.from_record(stored.turn_changes).study_steps == ["lock_scope"]


def test_a_second_undo_is_refused(chat: _Chat) -> None:
    changes = TurnChanges()
    changes.note_study("lock_scope")
    row = chat.reply(changes)
    undo_turn(chat.db, chat.access, chat.session.id, row.id)

    with pytest.raises(ConflictError):
        undo_turn(chat.db, chat.access, chat.session.id, row.id)


def test_a_turn_that_is_not_the_last_reply_is_refused(chat: _Chat) -> None:
    changes = TurnChanges()
    changes.note_study("lock_scope")
    old = chat.reply(changes)
    chat.prompt = add_prompt(chat.db, chat.session)
    chat.reply(changes)

    with pytest.raises(ConflictError):
        undo_turn(chat.db, chat.access, chat.session.id, old.id)


def test_an_open_turn_and_a_turn_without_a_record_are_refused(chat: _Chat) -> None:
    changes = TurnChanges()
    changes.note_study("lock_scope")
    open_row = chat.reply(changes, status=MessageStatus.STREAMING)
    with pytest.raises(ConflictError) as running:
        undo_turn(chat.db, chat.access, chat.session.id, open_row.id)
    # The client keeps its undo mark for a turn that is still running.
    assert running.value.code == ErrorCode.TURN_RUNNING
    open_row.status = MessageStatus.COMPLETE
    open_row.turn_changes = None
    chat.db.commit()

    with pytest.raises(ConflictError):
        undo_turn(chat.db, chat.access, chat.session.id, open_row.id)


def test_undo_moves_the_turn_snapshot_back_to_its_base(
    chat: _Chat, tmp_path: Path
) -> None:
    _, row = _edited_workdir(chat, tmp_path)
    card = _card(row)
    row.tree_sha = card.to_tree
    chat.db.commit()

    undo_turn(chat.db, chat.access, chat.session.id, row.id)

    chat.db.expire_all()
    # The next turn bases its diff on this, so it must not hold the undone edits.
    assert chat.db.get(AgentMessage, row.id).tree_sha == card.from_tree


def test_a_turn_diffs_from_its_start_so_undo_keeps_earlier_edits(
    chat: _Chat, tmp_path: Path
) -> None:
    project: Project = chat.project
    project.workflow_sha = "a" * 40
    chat.db.commit()
    wd = clone_seeded(
        project, tmp_path, {"config.yaml": "scenario: base\n", "notes.md": "mine\n"}
    )
    # An edit from before the turn: the user's own, or an earlier session's.
    (wd / "notes.md").write_text("user edit\n")
    row = chat.reply(_own("config.yaml"))
    snapshot_turn_base(project.id, row.id)
    (wd / "config.yaml").write_text("scenario: agent\n")

    card = snapshot_turn(chat.db, chat.session.id, row.id)

    assert card is not None
    assert [f.path for f in card.files] == ["config.yaml"]
    assert restore_paths(project, card.from_tree, card.to_tree).restored == 1
    assert (wd / "notes.md").read_text() == "user edit\n"
    assert (wd / "config.yaml").read_text() == "scenario: base\n"


def _started(
    chat: _Chat, changes: TurnChanges, tmp_path: Path
) -> tuple[Path, AgentMessage]:
    """A cloned workdir and a reply whose start snapshot is taken."""
    project: Project = chat.project
    project.workflow_sha = "a" * 40
    chat.db.commit()
    wd = clone_seeded(
        project, tmp_path, {"config.yaml": "scenario: base\n", "notes.md": "mine\n"}
    )
    row = chat.reply(changes)
    snapshot_turn_base(project.id, row.id)
    return wd, row


def test_a_file_another_writer_changed_during_the_turn_is_not_the_turns(
    chat: _Chat, tmp_path: Path
) -> None:
    wd, row = _started(chat, _own("config.yaml"), tmp_path)
    (wd / "config.yaml").write_text("scenario: agent\n")
    # The user saves a file while the agent is thinking.
    (wd / "notes.md").write_text("user edit\n")

    card = snapshot_turn(chat.db, chat.session.id, row.id)

    assert card is not None
    assert [f.path for f in card.files] == ["config.yaml"]
    assert restore_paths(chat.project, card.from_tree, card.to_tree).restored == 1
    assert (wd / "notes.md").read_text() == "user edit\n"
    assert (wd / "config.yaml").read_text() == "scenario: base\n"


def test_a_turn_whose_tool_calls_went_untracked_lists_its_files_but_keeps_them(
    chat: _Chat, tmp_path: Path
) -> None:
    changes = _own("config.yaml")
    changes.note_untracked()
    wd, row = _started(chat, changes, tmp_path)
    (wd / "config.yaml").write_text("scenario: agent\n")
    (wd / "notes.md").write_text("user edit\n")

    card = snapshot_turn(chat.db, chat.session.id, row.id)

    assert card is not None
    assert [f.path for f in card.files] == ["config.yaml", "notes.md"]
    assert not card.restorable


def test_a_regenerated_reply_diffs_from_the_first_attempts_start(
    chat: _Chat, tmp_path: Path
) -> None:
    project: Project = chat.project
    project.workflow_sha = "a" * 40
    chat.db.commit()
    wd = clone_seeded(project, tmp_path, {"config.yaml": "scenario: base\n"})
    first = chat.reply(_own("config.yaml"))
    snapshot_turn_base(project.id, first.id)
    (wd / "config.yaml").write_text("scenario: first\n")
    snapshot_turn(chat.db, chat.session.id, first.id)
    first.active = False
    chat.db.commit()
    second = chat.reply(_own("added.txt"))
    snapshot_turn_base(project.id, second.id)
    (wd / "added.txt").write_text("new\n")

    card = snapshot_turn(chat.db, chat.session.id, second.id)

    # The superseded attempt's edit stays on disk, so the new card holds it too.
    assert card is not None
    assert [f.path for f in card.files] == ["added.txt", "config.yaml"]


def test_a_regenerated_reply_keeps_an_edit_made_between_the_attempts(
    chat: _Chat, tmp_path: Path
) -> None:
    project: Project = chat.project
    project.workflow_sha = "a" * 40
    chat.db.commit()
    wd = clone_seeded(
        project, tmp_path, {"config.yaml": "scenario: base\n", "notes.md": "mine\n"}
    )
    first = chat.reply(_own("config.yaml"))
    snapshot_turn_base(project.id, first.id)
    (wd / "config.yaml").write_text("scenario: first\n")
    snapshot_turn(chat.db, chat.session.id, first.id)
    first.active = False
    chat.db.commit()
    # The user's edit between the attempts is not the regenerated reply's.
    (wd / "notes.md").write_text("user edit\n")
    second = chat.reply(_own("added.txt"))
    snapshot_turn_base(project.id, second.id)
    (wd / "added.txt").write_text("new\n")

    card = snapshot_turn(chat.db, chat.session.id, second.id)

    assert card is not None
    assert [f.path for f in card.files] == ["added.txt", "config.yaml"]
    assert restore_paths(project, card.from_tree, card.to_tree).restored == 2
    assert (wd / "notes.md").read_text() == "user edit\n"
    assert (wd / "config.yaml").read_text() == "scenario: base\n"
    assert not (wd / "added.txt").exists()


def test_an_undo_that_another_undo_won_meanwhile_is_refused_untouched(
    chat: _Chat, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    # The run's cancel commits, which drops the first row lock: without it the
    # other session's write would wait on a lock its own caller holds.
    changes = TurnChanges()
    changes.note_run(chat.run(RunStatus.RUNNING).id)
    wd, row = _edited_workdir(chat, tmp_path, changes)
    row_id = row.id

    def concurrent_win(state: ORMExecuteState) -> None:
        # The other undo commits just before this one locks the row again.
        relock = (
            state.is_column_load
            and "FOR UPDATE" in str(state.statement)
            and any(m.class_ is AgentMessage for m in state.all_mappers)
        )
        if not relock:
            return
        with new_session() as other:
            won = other.get(AgentMessage, row_id)
            won.turn_changes = {**won.turn_changes, "undone": {}}
            other.commit()

    event.listen(chat.db, "do_orm_execute", concurrent_win)
    request.addfinalizer(
        lambda: event.remove(chat.db, "do_orm_execute", concurrent_win)
    )

    with pytest.raises(ConflictError):
        undo_turn(chat.db, chat.access, chat.session.id, row_id)

    assert (wd / "config.yaml").read_text() == "scenario: agent\n"
    assert (wd / "added.txt").exists()


def test_a_second_undo_while_the_first_writes_its_reports_is_refused(
    chat: _Chat, request: pytest.FixtureRequest
) -> None:
    made = chat.report("fresh")
    changes = TurnChanges()
    changes.note_report_created(made.id)
    row = chat.reply(changes)
    row_id, session_id = row.id, chat.session.id
    refusals: list[ConflictError] = []

    def retry_on_delete(db: Session, *_args: object) -> None:
        if refusals or not any(isinstance(o, Report) for o in db.deleted):
            return
        with new_session() as other:
            try:
                undo_turn(other, chat.access, session_id, row_id)
            except ConflictError as refused:
                refusals.append(refused)

    event.listen(chat.db, "before_flush", retry_on_delete)
    request.addfinalizer(lambda: event.remove(chat.db, "before_flush", retry_on_delete))

    undo_turn(chat.db, chat.access, session_id, row_id)

    assert len(refusals) == 1
    assert chat.db.get(Report, made.id) is None


def test_a_failed_file_restore_leaves_the_reports_and_the_turn_undoable(
    chat: _Chat, tmp_path: Path
) -> None:
    made = chat.report("fresh")
    edited = chat.report("agent text")
    made_id, edited_id = made.id, edited.id
    changes = TurnChanges()
    changes.note_report_created(made_id)
    changes.note_report_edited(edited_id, "pre-turn text")
    _, row = _edited_workdir(chat, tmp_path, changes)
    row_id = row.id
    # The base tree is gone from the object store, so the restore fails.
    envelope = AgentMessageParts.model_validate(row.parts)
    for part in envelope.parts:
        if isinstance(part, ChangeCardPart):
            part.from_tree = "0" * 40
    row.parts = envelope.model_dump(mode="json")
    chat.db.commit()

    with pytest.raises(UnprocessableError):
        undo_turn(chat.db, chat.access, chat.session.id, row_id)

    chat.db.rollback()
    chat.db.expire_all()
    assert chat.db.get(Report, made_id) is not None
    assert chat.db.get(Report, edited_id).markdown == "agent text"
    assert chat.db.get(AgentMessage, row_id).turn_changes.get("undone") is None


def test_the_card_trees_of_a_regenerated_reply_outlive_a_gc(
    chat: _Chat, tmp_path: Path
) -> None:
    project: Project = chat.project
    project.workflow_sha = "a" * 40
    chat.db.commit()
    wd = clone_seeded(
        project, tmp_path, {"config.yaml": "scenario: base\n", "notes.md": "mine\n"}
    )
    first = chat.reply(_own("config.yaml"))
    snapshot_turn_base(project.id, first.id)
    (wd / "config.yaml").write_text("scenario: first\n")
    snapshot_turn(chat.db, chat.session.id, first.id)
    first.active = False
    chat.db.commit()
    (wd / "notes.md").write_text("user edit\n")
    second = chat.reply(_own("added.txt"))
    snapshot_turn_base(project.id, second.id)
    (wd / "added.txt").write_text("new\n")
    card = snapshot_turn(chat.db, chat.session.id, second.id)
    assert card is not None

    # Both trees are grafts no snapshot wrote, so only their anchors keep them.
    subprocess.run(
        ["git", "-c", "gc.reflogExpireUnreachable=now", "gc", "--prune=now", "-q"],
        cwd=wd,
        check=True,
    )

    assert restore_paths(project, card.from_tree, card.to_tree).restored == 2
    assert (wd / "config.yaml").read_text() == "scenario: base\n"
