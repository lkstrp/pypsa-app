"""Dispatching a new run: a QUEUED row and its job, local or HPC alike.

The row and its ``run`` job are inserted in one commit, keyed on the project so a
project's runs never overlap. A submission failure surfaces as a FAILED or
CRASHED run once the job executes, never here.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from pypsa_app.backend.errors import (
    DeliveryPendingError,
    NotFoundError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import (
    AgentMessage,
    ComputeBackendRow,
    MessageStatus,
    Project,
    ProjectRole,
    Run,
    RunDelivery,
    RunInput,
    RunStatus,
)
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.metering.wallets import admit
from pypsa_app.backend.services.projects.history import commit_pending, commit_run
from pypsa_app.backend.services.projects.publish import (
    REQUEST_LOCK_WAIT,
    ensure_current,
)
from pypsa_app.backend.services.projects.source import fill_project
from pypsa_app.backend.services.projects.template import is_unfilled
from pypsa_app.backend.services.runs.backends import (
    get_user_backends,
    select_backend,
)
from pypsa_app.backend.services.runs.compute.resolve import resolve_backend
from pypsa_app.backend.services.runs.config_snapshot import read_run_config
from pypsa_app.backend.services.runs.inputs import collect_inputs
from pypsa_app.backend.services.runs.live import label_for
from pypsa_app.backend.services.runs.run_folder_record import (
    guest_image,
    render_record,
)
from pypsa_app.backend.workdir import history
from pypsa_app.backend.workdir.git import ProjectFileError, printable_path
from pypsa_app.backend.workdir.paths import (
    folder_present,
    has_workflow,
    is_half_rebuilt,
    not_ready_error,
    project_dir,
    require_git,
    run_config_path,
    run_record_path,
)
from pypsa_app.backend.workdir.tree import read_workflow_layout
from runner.snakemake_args import (
    SnakemakeArgsError,
    names_snakefile,
    parse_client_args,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import StudyRun, User
    from pypsa_app.backend.services.access.policy import Access
    from pypsa_app.backend.services.runs.inputs import InputFile

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RunCreateParams:
    """The run-creation inputs shared by the human and agent creation routes."""

    workflow: str
    configfile: str | None = None
    snakemake_args: list[str] | None = None
    agent_session_id: uuid.UUID | None = None
    # A pre-minted id, for a caller that writes files keyed by it before dispatch.
    run_id: uuid.UUID | None = None
    # Inserted in the run's own commit, so a run never exists without its row.
    study_run: StudyRun | None = None
    # The config the run reads, for a caller that has it as text and not as a file.
    config_text: str | None = None
    # What the run commit calls the run, by default its label.
    name: str | None = None


def refuse_undelivered(db: Session, project: Project) -> None:
    """Refuse while an earlier run's changes are not delivered yet."""
    unpublished = db.execute(
        select(Run.id, Run.delivery_note)
        .where(Run.project_id == project.id, Run.delivery == RunDelivery.PENDING)
        .order_by(Run.created_at)
        .limit(1)
    ).first()
    if unpublished is not None:
        run_id, note = unpublished
        msg = "an earlier run's changes are not published yet, try again shortly"
        if note:
            msg = f"{msg} ({note.rstrip('.')})"
        raise DeliveryPendingError(msg, run_id)


def resolve_run_target(
    db: Session,
    *,
    access: Access,
    backend_id: uuid.UUID | None = None,
    backend_name: str | None = None,
) -> tuple[ComputeBackendRow, str]:
    """Resolve the backend and workflow string a run executes with.

    One resolver for both creation routes (human and agent), so backend
    selection and workflow-readiness rules apply identically everywhere,
    down to the error details. Returns the workflow as ``project.path`` for a
    registered project (its own checkout, run in place) or
    ``project.workflow_url`` for a provisioned one (its filled workflow), whose
    directory stands in where it has no URL.
    The human route picks a backend by id, the assistant by name. The EDITOR
    gate runs first, so a viewer is refused before any 409 or 422. Blocking, as it
    asks git about a registered folder.
    """
    require(access, ProjectRole.EDITOR)
    user, project = access.user, access.project
    refuse_undelivered(db, project)
    backend = select_backend(
        get_user_backends(user, db), backend_id=backend_id, name=backend_name
    )

    # An inactive or unbuildable row still selects, so refuse it before any row insert.
    resolve_backend(backend, project.id)

    if project.path is not None:
        require_git(project)
        return backend, project.path

    # A snapshot is the source of truth, so a cold workdir is rebuilt before the run.
    restorable = is_unfilled(project) or (
        project.snapshot_version is not None and project.workflow_sha is not None
    )
    if not (restorable or folder_present(project)):
        raise not_ready_error(project)
    # A copy of a repository without an origin has no URL.
    return backend, project.workflow_url or str(project_dir(project))


def _insert_run(  # noqa: PLR0913 what the dispatch captured for the one row
    db: Session,
    *,
    user: User,
    project: Project,
    project_id: uuid.UUID,
    backend: ComputeBackendRow,
    params: RunCreateParams,
    run_id: uuid.UUID,
    inputs: list[InputFile],
    config_snapshot: str | None,
    record_snapshot: str,
    keep: list[str],
    git_sha: str | None,
) -> Run:
    """Insert the QUEUED row and its job, blocking.

    It refuses while unpublished under the project row lock.
    """
    # `project_id` is passed in: reading the expired `project` raises once another
    # delete removed its row.
    locked = select(Project.id).where(Project.id == project_id).with_for_update()
    if db.scalar(locked) is None:
        # A project delete held the lock and won.
        db.rollback()
        msg = "Project not found"
        raise NotFoundError(msg)
    user_head_sha = history.seen_head(project)
    try:
        refuse_undelivered(db, project)
    except DeliveryPendingError:
        db.rollback()
        raise
    run = Run(
        id=run_id,
        backend_id=backend.id,
        project_id=project.id,
        user_id=user.id,
        agent_session_id=params.agent_session_id,
        workflow=params.workflow,
        configfile=params.configfile,
        snakemake_args=params.snakemake_args,
        keep=keep,
        config_snapshot=config_snapshot,
        record_snapshot=record_snapshot,
        git_sha=git_sha,
        user_head_sha=user_head_sha,
        status=RunStatus.QUEUED,
        study_id=params.study_run.study_id if params.study_run else None,
    )
    db.add(run)
    db.add_all(
        RunInput(
            run_id=run_id,
            path=item.path,
            size=item.size,
            hash=item.hash,
            reason=item.reason,
        )
        for item in inputs
    )
    if params.study_run is not None:
        db.add(params.study_run)
    queue.enqueue(db, "run", run.id, group_key=f"project:{project.id}")
    db.commit()
    db.refresh(run, ["backend", "agent_session"])
    return run


def _commit_changes(
    db: Session,
    *,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    session_id: uuid.UUID | None,
) -> None:
    """Commit what is pending, blocking.

    Of a turn's dispatch, the turn is credited with what its record lists.
    Raises `ProjectFileError` for a file the user has to change first.
    """
    turn_id = None
    if session_id is not None:
        turn_id = db.scalar(
            select(AgentMessage.id)
            .where(
                AgentMessage.session_id == session_id,
                AgentMessage.role == "assistant",
                AgentMessage.status == MessageStatus.STREAMING,
            )
            .order_by(AgentMessage.created_at.desc())
            .limit(1)
        )
    # The commit takes the history lock, so no transaction may stay open: a caller
    # may hand over rows it has flushed.
    db.commit()
    try:
        commit_pending(project_id, user_id=user_id, turn_id=turn_id)
    except ProjectFileError:
        raise
    except Exception as exc:
        logger.exception(
            "Committing before a run failed", extra={"project_id": str(project_id)}
        )
        msg = "The project's changes could not be committed, try again shortly."
        raise UnavailableError(msg) from exc


def _collect_inputs(project: Project, config_text: str | None) -> list[InputFile]:
    try:
        return collect_inputs(project, config_text)
    except OSError as exc:
        root = project_dir(project)
        denied = isinstance(exc, PermissionError) and exc.filename is not None
        if denied and Path(exc.filename).is_relative_to(root):
            path = printable_path(str(Path(exc.filename).relative_to(root)))
            msg = (
                f"The app has no permission to read {path!r}. "
                "Make it readable or move it out of the project."
            )
            raise ProjectFileError(msg) from exc
        logger.exception(
            "Listing a run's inputs failed", extra={"project_id": str(project.id)}
        )
        msg = "The project's data files could not be read, try again shortly."
        raise UnavailableError(msg) from exc


def _commit_run(
    db: Session,
    *,
    project: Project,
    user_id: uuid.UUID,
    run_id: uuid.UUID,
    name: str,
    files: dict[str, str],
) -> str | None:
    """Commit the run folder and return the commit the run is of, blocking.

    It refuses while unpublished, as the insert would only do so after the commit.
    """
    project_id = project.id
    refuse_undelivered(db, project)
    # The commit takes the history lock, so no transaction may stay open.
    db.commit()
    try:
        return commit_run(
            project_id, user_id=user_id, run_id=run_id, name=name, files=files
        )
    except ProjectFileError:
        raise
    except Exception as exc:
        logger.exception(
            "Committing a run folder failed", extra={"project_id": str(project_id)}
        )
        msg = "The run's files could not be committed, try again shortly."
        raise UnavailableError(msg) from exc


async def ensure_workdir(
    db: Session, project: Project, *, wait: float | None = REQUEST_LOCK_WAIT
) -> None:
    """Fill an unfilled project, then restore a cold or half rebuilt workdir.

    Both commit `db`'s open transaction, so the wait for the workdir lock holds no
    connection. `wait` limits it, as in `workdir_lock`.
    """
    if is_unfilled(project):
        await run_in_threadpool(fill_project, db, project, wait=wait)
    if folder_present(project) and not is_half_rebuilt(project):
        return
    await run_in_threadpool(_restore_workdir, db, project, wait=wait)
    # It may return without restoring, so a later layout read can be empty.
    if not folder_present(project):
        raise not_ready_error(project)


def _restore_workdir(db: Session, project: Project, *, wait: float | None) -> None:
    project_id = project.id
    db.commit()
    try:
        ensure_current(project_id, wait=wait)
    except UnavailableError:
        raise
    except Exception as exc:
        logger.exception(
            "Restoring the workdir failed", extra={"project_id": str(project_id)}
        )
        msg = "The project's workdir could not be restored, try again shortly."
        raise UnavailableError(msg) from exc
    db.refresh(project)


async def dispatch_run(
    db: Session,
    *,
    access: Access,
    backend: ComputeBackendRow,
    params: RunCreateParams,
) -> Run:
    """Insert the run row and its job for ``backend`` in one commit."""
    require(access, ProjectRole.EDITOR)
    user, project = access.user, access.project
    # Kept for `_insert_run`, which gets `project` expired.
    project_id = project.id
    await run_in_threadpool(admit, db, user)
    # Before any other side effect, so a malformed flag refuses cleanly.
    try:
        parse_client_args(params.snakemake_args)
    except SnakemakeArgsError as e:
        raise UnprocessableError(str(e)) from e
    # Git was asked for by `resolve_run_target`, ahead of this.
    if (
        project.path is not None
        and not has_workflow(project)
        and not names_snakefile(params.snakemake_args)
    ):
        raise not_ready_error(project)
    # The layout, config and inputs below read the workdir, which may be cold.
    await ensure_workdir(db, project)
    run_id = params.run_id or uuid.uuid4()
    # Read before anything is written, so a bad file refuses the create.
    layout = await run_in_threadpool(read_workflow_layout, project)
    keep = layout.keep if layout is not None else []
    config_text = params.config_text
    if config_text is None:
        config_text = await run_in_threadpool(
            read_run_config, project, params.configfile
        )
    await run_in_threadpool(
        _commit_changes,
        db,
        project_id=project.id,
        user_id=user.id,
        session_id=params.agent_session_id,
    )
    inputs = await run_in_threadpool(_collect_inputs, project, config_text)
    name = params.name or label_for(params.configfile, params.workflow)
    record = render_record(
        run_id=run_id,
        name=name,
        args=params.snakemake_args or [],
        with_config=config_text is not None,
        # A bundle run's config is composed from no file, a change run's has one.
        config_source=None
        if params.study_run and params.study_run.bundle
        else params.configfile,
        image=await guest_image(backend, project.id),
        inputs=inputs,
    )
    files = {run_record_path(run_id): record}
    if config_text is not None:
        files = {run_config_path(run_id): config_text, **files}
    git_sha = await run_in_threadpool(
        _commit_run,
        db,
        project=project,
        user_id=user.id,
        run_id=run_id,
        name=name,
        files=files,
    )

    run = await run_in_threadpool(
        _insert_run,
        db,
        user=user,
        project=project,
        project_id=project_id,
        backend=backend,
        params=params,
        run_id=run_id,
        inputs=inputs,
        config_snapshot=config_text,
        record_snapshot=record,
        keep=keep,
        git_sha=git_sha,
    )

    logger.info(
        "Run dispatched",
        extra={"run_id": str(run.id), "user": user.username},
    )
    return run


__all__ = [
    "RunCreateParams",
    "dispatch_run",
    "ensure_workdir",
    "resolve_run_target",
]
