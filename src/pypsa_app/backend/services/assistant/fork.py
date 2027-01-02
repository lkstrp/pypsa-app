"""Branch a session at an earlier message into a new session on a copied project."""

from __future__ import annotations

import shutil
import uuid
from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.database import (
    FORK_NAMESPACE,
    OwnerLock,
    try_advisory_xact_lock,
)
from pypsa_app.backend.errors import (
    ConflictError,
    NotFoundError,
    TooManyRequestsError,
    UnprocessableError,
)
from pypsa_app.backend.models import (
    OPEN_STATUSES,
    AgentMessage,
    AgentRun,
    AgentSession,
    Document,
    DocumentVersion,
    MessageStatus,
    ProjectRole,
    Study,
)
from pypsa_app.backend.schemas.agent_fork import AgentSessionForkResponse
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.assistant.graph import fork_document, main_step_ids
from pypsa_app.backend.services.assistant.session_view import session_view
from pypsa_app.backend.services.assistant.turn_open import (
    copy_thread_message,
    open_fork_reply_turn,
)
from pypsa_app.backend.services.assistant.versions import PROMPT_ROLES
from pypsa_app.backend.services.documents.chat_uses import pinned_versions
from pypsa_app.backend.services.projects.fork import (
    IdMap,
    copy_project,
    copy_project_files,
)
from pypsa_app.backend.services.projects.locks import (
    REQUEST_LOCK_WAIT,
    tool_calls_held_off,
    workdir_lock,
)
from pypsa_app.backend.services.projects.project import owner_project_response
from pypsa_app.backend.workdir.paths import (
    create_session_dir,
    project_dir,
    require_git,
)

if TYPE_CHECKING:
    from collections.abc import Collection

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, User
    from pypsa_app.backend.services.access.policy import Access
    from pypsa_app.backend.services.assistant.session_log import SessionLog


@dataclass
class ForkResult:
    session: AgentSession
    project: Project
    message_id: uuid.UUID | None


async def fork_response(
    log: SessionLog, db: Session, user: User, result: ForkResult
) -> AgentSessionForkResponse:
    """Return the branch in full, its project, and the queued reply if any."""
    return AgentSessionForkResponse(
        session=await session_view(log, db, result.session),
        project=owner_project_response(result.project, user),
        message_id=result.message_id,
    )


def _find_target(
    db: Session, session: AgentSession, message_id: uuid.UUID
) -> AgentMessage:
    target = next((m for m in session.messages if m.id == message_id), None)
    if target is None or target.step_id not in main_step_ids(db, session.id):
        msg = "Message not found"
        raise NotFoundError(msg)
    if target.role == "event":
        msg = "A fork needs a user message or a completed assistant message"
        raise UnprocessableError(msg)
    if target.role == "assistant" and target.status != MessageStatus.COMPLETE:
        msg = "Only a completed assistant message can be forked at"
        raise UnprocessableError(msg)
    return target


def _thread_to(session: AgentSession, target: AgentMessage) -> list[AgentMessage]:
    """Return the rows the branch keeps.

    Each earlier prompt comes with its active reply, then the target (an assistant
    target's prompt first).
    """
    replies = {m.prompt_id: m for m in session.messages if m.active and m.prompt_id}
    prompt_id = target.prompt_id if target.role == "assistant" else target.id
    kept: list[AgentMessage] = []
    for message in session.messages:
        if message.role not in PROMPT_ROLES or message.prompt_id is not None:
            continue
        kept.append(message)
        if message.id == prompt_id:
            break
        if message.id in replies:
            kept.append(replies[message.id])
    if target.role == "assistant":
        kept.append(target)
    return kept


def _pins(kept: list[AgentMessage]) -> dict[tuple[uuid.UUID, int], uuid.UUID]:
    """Return each document version the messages pin, with the first that does."""
    pins: dict[tuple[uuid.UUID, int], uuid.UUID] = {}
    for message in kept:
        for pin in pinned_versions(message.parts):
            pins.setdefault(pin, message.id)
    return pins


def _shown_versions(
    db: Session,
    kept_ids: Collection[uuid.UUID],
    pins: Collection[tuple[uuid.UUID, int]],
) -> dict[uuid.UUID, set[int]]:
    """Return the versions the kept messages made or pin, by document."""
    made = db.execute(
        select(DocumentVersion.document_id, DocumentVersion.number).where(
            DocumentVersion.message_id.in_(kept_ids)
        )
    )
    found: defaultdict[uuid.UUID, set[int]] = defaultdict(set)
    for document_id, number in (*made.tuples(), *pins):
        found[document_id].add(number)
    return found


def _move_versions(
    db: Session,
    project: Project,
    new_ids: dict[uuid.UUID, uuid.UUID],
    pins: dict[tuple[uuid.UUID, int], uuid.UUID],
    id_map: IdMap,
) -> None:
    """Point the copied versions at the copied messages.

    An unlisted one that no kept message made goes to the copy that pins it, so that
    deleting the branch's conversation takes it along.
    """
    pinned = {
        (id_map.get(document_id), number): new_ids[message_id]
        for (document_id, number), message_id in pins.items()
    }
    rows = db.execute(
        select(DocumentVersion, Document.listed)
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(Document.project_id == project.id)
    )
    for version, listed in rows.tuples():
        if version.message_id is not None and version.message_id in new_ids:
            version.message_id = new_ids[version.message_id]
        elif not listed:
            version.message_id = pinned[str(version.document_id), version.number]


def fork_session(
    db: Session,
    access: Access,
    user: User,
    session: AgentSession,
    message_id: uuid.UUID,
) -> ForkResult:
    """Copy the project and the thread up to ``message_id`` into a new session.

    A user message leaves a prompt nothing answers, so that fork queues the reply
    turn. Commits once. A failure rolls back and removes the partial directory.
    Raises ``UnavailableError`` while the project's files are being rebuilt,
    published or written by a tool call.
    """
    require(access, ProjectRole.VIEWER)
    # Held until the commit or rollback below, one copy per user at a time.
    if not try_advisory_xact_lock(db, OwnerLock(FORK_NAMESPACE, user.id)):
        msg = "another fork of yours is still being copied, try again"
        raise TooManyRequestsError(30, msg)
    target = _find_target(db, session, message_id)
    _refuse_open_turn(session)
    kept = _thread_to(session, target)
    # The copy is app-owned, and without git it would refuse every file write.
    if session.project.path is not None:
        require_git(session.project)

    new_session_id = uuid.uuid4()
    id_map = IdMap()
    id_map.add(session.id, new_session_id)
    new_ids = {m.id: uuid.uuid4() for m in kept}
    for old, new in new_ids.items():
        id_map.add(old, new)

    holder: list[Project] = []

    def copy_rows() -> tuple[AgentSession, uuid.UUID]:
        pins = _pins(kept)
        project, _ = copy_project(
            db,
            session.project,
            user,
            id_map=id_map,
            keep_unlisted=_shown_versions(db, new_ids, pins),
        )
        holder.append(project)
        branch = AgentSession(
            id=new_session_id,
            user_id=user.id,
            project_id=project.id,
            parent_session_id=session.id,
            parent_message_id=target.id,
            name=session.name,
            title_source=session.title_source,
            model_overrides=dict(session.model_overrides),
        )
        db.add(branch)
        db.flush()
        step_id = fork_document(db, session.id, target.step_id, new_session_id)
        for old in kept:
            db.add(
                copy_thread_message(
                    old,
                    message_id=new_ids[old.id],
                    session_id=new_session_id,
                    step_id=step_id,
                    prompt_id=new_ids[old.prompt_id] if old.prompt_id else None,
                    remap=id_map.remap,
                )
            )
            db.flush()
        _move_versions(db, project, new_ids, pins, id_map)
        _copy_runs(db, session, new_ids, new_session_id, id_map)
        _copy_studies(db, session, project, new_session_id, id_map)
        db.flush()
        copy_project_files(
            session.project, project, session_ids={session.id: new_session_id}
        )
        create_session_dir(project, new_session_id)
        return branch, new_ids[kept[-1].id]

    reply_id: uuid.UUID | None = None
    source_id = session.project.id
    try:
        # Ahead of the first write, so a waiting fork holds no write lock.
        with (
            workdir_lock(source_id, wait=REQUEST_LOCK_WAIT),
            tool_calls_held_off(source_id, wait=REQUEST_LOCK_WAIT),
        ):
            # A fill or rebuild that was waited for changed the project's row.
            db.refresh(session.project)
            # A turn opened during the wait may have changed the files.
            db.refresh(session, ["messages"])
            _refuse_open_turn(session)
            if target.role == "user":
                branch, reply_id = open_fork_reply_turn(db, copy_rows)
            else:
                branch, _ = copy_rows()
            db.commit()
    except BaseException:
        dest = project_dir(holder[0]) if holder else None
        db.rollback()
        if dest is not None:
            shutil.rmtree(dest, ignore_errors=True)
        raise
    return ForkResult(session=branch, project=holder[0], message_id=reply_id)


def _refuse_open_turn(session: AgentSession) -> None:
    if any(m.status in OPEN_STATUSES for m in session.messages):
        msg = "A turn is already running in this session"
        raise ConflictError(msg)


def _copy_runs(
    db: Session,
    session: AgentSession,
    new_ids: dict[uuid.UUID, uuid.UUID],
    new_session_id: uuid.UUID,
    id_map: IdMap,
) -> None:
    runs = db.scalars(
        select(AgentRun).where(
            AgentRun.session_id == session.id, AgentRun.message_id.in_(new_ids)
        )
    ).all()
    for run in runs:
        db.add(
            AgentRun(
                session_id=new_session_id,
                message_id=new_ids[run.message_id],
                agent=run.agent,
                parent_call_id=run.parent_call_id,
                call_id=run.call_id,
                input=id_map.remap(run.input),
                output=id_map.remap(run.output),
                status=run.status,
                error=run.error,
                requests=run.requests,
                input_tokens=run.input_tokens,
                output_tokens=run.output_tokens,
                cache_read_tokens=run.cache_read_tokens,
                cache_write_tokens=run.cache_write_tokens,
                started_at=run.started_at,
                finished_at=run.finished_at,
            )
        )


def _copy_studies(
    db: Session,
    session: AgentSession,
    project: Project,
    new_session_id: uuid.UUID,
    id_map: IdMap,
) -> None:
    studies = db.scalars(select(Study).where(Study.session_id == session.id)).all()
    for study in studies:
        db.add(
            Study(
                project_id=project.id,
                session_id=new_session_id,
                specs=id_map.remap(study.specs),
                bundle=id_map.remap(study.bundle),
                review=id_map.remap(study.review),
                review_bundle_hash=study.review_bundle_hash,
                created_at=study.created_at,
                updated_at=study.updated_at,
                closed_at=study.closed_at,
                result_run_id=study.result_run_id,
                leftovers_checked=study.leftovers_checked,
                leftover_edits=study.leftover_edits,
                workflow_base=study.workflow_base,
            )
        )
