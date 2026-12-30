"""Commit a project's pending changes, each by whoever made it."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import sqlalchemy as sa
from sqlalchemy import delete, select, update

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.models import (
    OPEN_STATUSES,
    AgentMessage,
    AgentSession,
    MessageStatus,
    Project,
    ProjectMember,
    ProjectRole,
    Run,
    RunStatus,
    RunTransfer,
    User,
    WorkdirWrite,
    utcnow,
)
from pypsa_app.backend.process.command import GIT_APP_EMAIL, GIT_APP_NAME
from pypsa_app.backend.services.projects.publish import history_lock, request_publish
from pypsa_app.backend.services.projects.template import is_unfilled
from pypsa_app.backend.services.runs.live import run_label
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir import git, history
from pypsa_app.backend.workdir.delivery import holds, read_journal
from pypsa_app.backend.workdir.git import ProjectFileError
from pypsa_app.backend.workdir.paths import (
    RUNS_DIR,
    has_git,
    is_half_rebuilt,
    project_dir,
    run_folder,
)
from pypsa_app.backend.workdir.tree import (
    changed_after,
    remove_app_folder,
    write_app_text,
)
from runner.plugin.pypsa_app_snapshot import NOT_THERE

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

_APP = history.Identity(GIT_APP_NAME, GIT_APP_EMAIL)


@dataclass
class _Commit:
    author: history.Identity
    subject: str
    paths: set[str]
    trailers: list[tuple[str, str]] = field(default_factory=list)


def user_identity(user: User) -> history.Identity:
    """Return the identity a user's commits carry, without the account's email.

    Every reader of the project can download its commits.
    """
    base_url = settings.app.base_url
    host = urlsplit(base_url).hostname if base_url else None
    return history.Identity(user.username, f"{user.username}@{host or 'localhost'}")


def commit_pending(
    project_id: uuid.UUID,
    *,
    user_id: uuid.UUID | None,
    turn_id: uuid.UUID | None = None,
) -> str | None:
    """Commit what is pending in the project's workdir and return the tip.

    None without git. `user_id` is credited with what nothing else
    explains.
    Raises `UnavailableError` for a workdir that is only half rebuilt. Takes the
    history lock, so no transaction may be open around the call.
    """
    with new_session() as db:
        project = db.get(Project, project_id)
        if project is None or is_unfilled(project) or not has_git(project):
            return None
        refuse_half_rebuilt(project)
        written = db.scalar(
            select(WorkdirWrite.id)
            .where(WorkdirWrite.project_id == project_id)
            .limit(1)
        )
    # Ahead of the files, so what completes from here on is left for the next pass.
    mark = utcnow()
    # Pending first: a tip read before it could be behind another caller's commit.
    if (
        written is None
        and not history.outside_head(project)
        and not history.pending_paths(project)
    ):
        with new_session() as db:
            _move_mark(db, project_id, mark)
            db.commit()
        return history.tip(project)
    with history_lock(project_id):
        return commit_pending_locked(project_id, user_id=user_id, turn_id=turn_id)


def commit_pending_locked(
    project_id: uuid.UUID,
    *,
    user_id: uuid.UUID | None,
    turn_id: uuid.UUID | None = None,
    filling: bool = False,
) -> str | None:
    """`commit_pending` for a caller that holds the history lock.

    A fill passes `filling`: what it brought is no turn's work.
    """
    with new_session() as db:
        project = db.get(Project, project_id)
        if project is None or not has_git(project):
            return None
        refuse_half_rebuilt(project)
        # Taken ahead of the files, so what completes from here on is left for
        # the next pass.
        mark = utcnow()
        # Ahead of the files, so every row read here has its file on disk and
        # dropping it below never loses an uncommitted write.
        writes = _writes(db, project_id)
    _commit_outside(project, writes, filling=filling)
    head = history.tip(project)
    if head is None:
        return None
    # One reading of the files for the whole pass, as a large project takes a while.
    tree = git.snapshot_tree(project, head)
    pending = git.changed_paths(project, head, tree)
    if pending:
        # A pending request keeps a materialise from resetting HEAD below a
        # commit that no snapshot holds yet.
        with new_session() as db:
            request_publish(
                db,
                project_id,
                cause="turn" if turn_id else "write",
                message_id=turn_id,
            )
            db.commit()
            # Read again, as a write may have landed while the files were read. Its
            # row stays for the next pass, only the author is taken from it here.
            known = _writes(db, project_id)
        commits = _plan(
            project,
            pending,
            known,
            since=_since(project),
            user_id=user_id,
            turn_id=turn_id,
            filling=filling,
        )
        for commit in commits:
            history.commit_paths(
                project,
                commit.paths,
                author=commit.author,
                subject=commit.subject,
                trailers=commit.trailers,
                tree=tree,
            )
    # One transaction after the commits, so a pass that dies before it leaves the
    # mark and the rows for the next, which finds only what is still pending.
    with new_session() as db:
        _move_mark(db, project_id, mark)
        db.execute(
            delete(WorkdirWrite).where(WorkdirWrite.id.in_([w.id for w in writes]))
        )
        db.commit()
    return history.tip(project)


def record_outside(project_id: uuid.UUID) -> None:
    """Record a move of the user's HEAD, leaving what else is pending as it is.

    Takes the history lock, so no transaction may be open around the call.
    """
    with new_session() as db:
        project = db.get(Project, project_id)
        if project is None or is_unfilled(project) or not has_git(project):
            return
        if not history.outside_head(project):
            return
        refuse_half_rebuilt(project)
    with history_lock(project_id):
        with new_session() as db:
            writes = _writes(db, project_id)
        _commit_outside(project, writes)


def _commit_outside(
    project: Project, writes: list[WorkdirWrite], *, filling: bool = False
) -> None:
    """Commit a move of the user's HEAD, if any. The caller holds the history lock.

    What was written through the app, or a turn still has to commit, stays pending
    as long as the file has not changed since.
    """
    head = history.outside_head(project)
    if head is None:
        return
    with new_session() as db:
        # Read again, as a pass may have moved the mark before the lock was taken.
        current = db.get(Project, project.id)
        if current is None:
            return
        replies = _replies(db, current, since=_since(current), filling=filling)
        owner = db.scalar(
            select(ProjectMember.user_id)
            .where(
                ProjectMember.project_id == project.id,
                ProjectMember.role == ProjectRole.OWNER,
            )
            .order_by(ProjectMember.created_at, ProjectMember.user_id)
            .limit(1)
        )
        author = _author(db, owner)
    claims = [(write.path, write.created_at) for write in writes]
    claims += [
        (path, datetime.fromisoformat(noted))
        for reply in replies
        for path, noted in _record(reply).get("paths", {}).items()
    ]
    # A claim is void once the file changed after it, as a switch rewrites the file.
    keep = {path for path, at in claims if not changed_after(project, path, at)}
    history.commit_outside(project, head, keep=keep, author=author)


def commit_run(
    project_id: uuid.UUID,
    *,
    user_id: uuid.UUID,
    run_id: uuid.UUID,
    name: str,
    files: dict[str, str],
) -> str | None:
    """Write a run folder's `files`, commit them alone and return the run's commit.

    That is the tip when the workflow ignores the folder. Without git nothing is
    written and it returns None. Takes the history lock, so no transaction may be
    open around the call.
    """
    with history_lock(project_id):
        with new_session() as db:
            project = db.get(Project, project_id)
            user = db.get(User, user_id)
        if project is None or user is None or not has_git(project):
            return None
        refuse_half_rebuilt(project)
        try:
            for path, text in files.items():
                write_app_text(project, path, text)
        except OSError as exc:
            if exc.errno not in NOT_THERE:
                remove_app_folder(project, run_folder(run_id))
                raise
            msg = f"{RUNS_DIR} must be a folder of the project, not a file or a link"
            raise ProjectFileError(msg) from exc
        try:
            with new_session() as db:
                request_publish(db, project_id, cause="write")
                db.commit()
            sha = history.commit_paths(
                project,
                set(files),
                author=user_identity(user),
                subject=f"Run {name}",
                trailers=[("Run", str(run_id))],
            )
        except Exception:
            remove_app_folder(project, run_folder(run_id))
            raise
        if sha is not None:
            return sha
        head = history.tip(project)
        if head is not None:
            logger.warning(
                "The workflow ignores the run folder, no commit holds it",
                extra={"project_id": str(project_id), "run_id": str(run_id)},
            )
        return head


def commit_delivered(project_id: uuid.UUID, run_id: uuid.UUID, paths: set[str]) -> None:
    """Commit, as the run's, those of `paths` that still hold what it delivered.

    The caller holds the history lock, so no other commit takes them in between.
    """
    with new_session() as db:
        project = db.get(Project, project_id)
        run = db.get(Run, run_id)
        if project is None or run is None or not has_git(project):
            return
        author = _author(db, run.user_id)
        subject = f"Files written by run {run_label(run)}"
    refuse_half_rebuilt(project)
    head = history.tip(project)
    if head is None:
        return
    # Read ahead of the check, so an edit made after it is not committed.
    tree = git.snapshot_tree(project, head)
    workdir = project_dir(project)
    done = read_journal(workdir, run_id).done
    own = {
        path
        for path in paths
        if (row := done.get(path))
        and holds(workdir, path, row["kind"], row["digest"], row["target"])
    }
    if not own:
        return
    with new_session() as db:
        request_publish(db, project_id, cause="write")
        db.commit()
    history.commit_paths(
        project, own, author=author, subject=subject, trailers=[], tree=tree
    )


def _writes(db: Session, project_id: uuid.UUID) -> list[WorkdirWrite]:
    """Return the writes through the app that no pass has dropped yet, oldest first."""
    return list(
        db.scalars(
            select(WorkdirWrite)
            .where(WorkdirWrite.project_id == project_id)
            .order_by(WorkdirWrite.created_at, WorkdirWrite.id)
        )
    )


def refuse_half_rebuilt(project: Project) -> None:
    """Raise `UnavailableError` while files still missing would read as deleted."""
    if is_half_rebuilt(project):
        msg = "The project's files are not restored yet"
        raise UnavailableError(msg)


def _move_mark(db: Session, project_id: uuid.UUID, mark: datetime) -> None:
    """Record that a pass left nothing pending at `mark`, never moving it back."""
    db.execute(
        update(Project)
        .where(
            Project.id == project_id,
            sa.or_(Project.committed_at.is_(None), Project.committed_at < mark),
        )
        # Not a change anyone made to the project.
        .values(committed_at=mark, updated_at=Project.updated_at)
    )


def _plan(
    project: Project,
    pending: set[str],
    writes: list[WorkdirWrite],
    *,
    since: datetime,
    user_id: uuid.UUID | None,
    turn_id: uuid.UUID | None,
    filling: bool,
) -> list[_Commit]:
    """Return the commits that hold `pending`, turns first, then writes, then the rest.

    Each path goes to the first that applies of a streaming turn that recorded it,
    a turn that recorded it and ended without its end commit, its last write through
    the app, by a turn or a user, the turn writing now, a run that ended since the
    last pass and after the path last changed, the running run that started before
    that change, `user_id`. A write newer than a turn's record of the path goes
    ahead of that turn.
    """
    with new_session() as db:
        replies = _replies(db, project, since=since, filling=filling)
        current = db.get(AgentMessage, turn_id) if turn_id else None
        # Only a streaming reply is writing now.
        writer = next(
            (
                r
                for r in replies
                if r.status == MessageStatus.STREAMING and _record(r).get("writing")
            ),
            None,
        )
        # The turn's record may miss paths, so what nobody else wrote is its own.
        untracked = current if current and _record(current).get("untracked") else None
        latest = {write.path: write for write in writes}
        ended_run = db.scalars(
            select(Run)
            .where(
                Run.project_id == project.id,
                Run.started_at.is_not(None),
                Run.completed_at > since,
                # A run elsewhere writes nothing here until it is delivered.
                Run.transfer.is_distinct_from(RunTransfer.RSYNC),
            )
            .order_by(Run.completed_at.desc())
            .limit(1)
        ).first()
        running = db.scalars(
            select(Run)
            .where(
                Run.project_id == project.id,
                Run.status == RunStatus.RUNNING,
                Run.started_at.is_not(None),
                Run.transfer.is_distinct_from(RunTransfer.RSYNC),
            )
            .order_by(Run.started_at)
            .limit(1)
        ).first()

        turns: dict[uuid.UUID, tuple[AgentMessage, set[str]]] = {}
        written: dict[tuple[uuid.UUID | None, str], set[str]] = {}
        by_run: dict[uuid.UUID, tuple[Run, set[str]]] = {}
        rest: set[str] = set()
        for path in sorted(pending):
            write = latest.get(path)
            reply = next((r for r in replies if _claims(r, path, write)), None)
            if reply is None and write is not None:
                if write.message_id is not None and not filling:
                    reply = db.get(AgentMessage, write.message_id)
                if reply is None:
                    written.setdefault((write.user_id, write.cause), set()).add(path)
                    continue
            reply = reply or writer or untracked
            if reply is not None:
                turns.setdefault(reply.id, (reply, set()))[1].add(path)
            elif run := _run_that_wrote(project, path, ended_run, running):
                by_run.setdefault(run.id, (run, set()))[1].add(path)
            else:
                rest.add(path)

        commits = [
            _turn_commit(reply, paths)
            for reply, paths in sorted(turns.values(), key=lambda t: t[0].created_at)
        ]
        for (author_id, cause), paths in written.items():
            verb = "Upload" if cause == "upload" else "Edit"
            subject = _naming(verb, paths)
            commits.append(_Commit(_author(db, author_id), subject, paths))
        for run, paths in by_run.values():
            subject = f"Files written by run {run_label(run)}"
            commits.append(_Commit(_author(db, run.user_id), subject, paths))
        if rest:
            subject = "Changes made outside the app"
            commits.append(_Commit(_author(db, user_id), subject, rest))
        return commits


def _since(project: Project) -> datetime:
    """Return when a pass last left nothing pending."""
    return project.committed_at or project.created_at


def _replies(
    db: Session, project: Project, *, since: datetime, filling: bool
) -> list[AgentMessage]:
    """Return the replies that may have uncommitted files, the streaming ones first."""
    replies = (
        select(AgentMessage)
        .join(AgentSession, AgentMessage.session_id == AgentSession.id)
        .where(
            AgentSession.project_id == project.id,
            AgentMessage.role == "assistant",
            sa.false() if filling else sa.true(),
        )
    )
    streaming = db.scalars(
        replies.where(AgentMessage.status == MessageStatus.STREAMING).order_by(
            AgentMessage.created_at.desc()
        )
    ).all()
    ended = db.scalars(
        replies.where(
            AgentMessage.status.not_in(OPEN_STATUSES),
            AgentMessage.completed_at > since,
        ).order_by(AgentMessage.completed_at.desc())
    )
    # A turn whose process died, or whose last commit failed.
    uncommitted = [reply for reply in ended if not _record(reply).get("committed")]
    return [*streaming, *uncommitted]


def _run_that_wrote(
    project: Project, path: str, ended: Run | None, running: Run | None
) -> Run | None:
    """Return the run that was going when `path` last changed."""
    if (
        ended is not None
        and ended.completed_at is not None
        and not changed_after(project, path, ended.completed_at)
    ):
        return ended
    if (
        running is not None
        and running.started_at is not None
        and changed_after(project, path, running.started_at)
    ):
        return running
    return None


def _record(reply: AgentMessage) -> dict[str, Any]:
    return reply.turn_changes or {}


def _claims(reply: AgentMessage, path: str, write: WorkdirWrite | None) -> bool:
    """Whether the turn recorded `path` and nobody else wrote it after that."""
    noted = _record(reply).get("paths", {}).get(path)
    if noted is None:
        return False
    return (
        write is None
        or write.message_id == reply.id
        or write.created_at <= datetime.fromisoformat(noted)
    )


def _author(db: Session, user_id: uuid.UUID | None) -> history.Identity:
    user = db.get(User, user_id) if user_id else None
    return user_identity(user) if user else _APP


def _naming(verb: str, paths: set[str]) -> str:
    what = next(iter(paths)) if len(paths) == 1 else f"{len(paths)} files"
    return f"{verb} {what}"


def _turn_commit(reply: AgentMessage, paths: set[str]) -> _Commit:
    requester = user_identity(reply.session.owner)
    return _Commit(
        history.ASSISTANT,
        # Not the reply's text: every reader gets the commits, the chat is private.
        _naming("Edit", paths),
        paths,
        [
            ("Session", str(reply.session_id)),
            ("Turn", str(reply.id)),
            ("Requested-by", f"{requester.name} <{requester.email}>"),
        ],
    )
