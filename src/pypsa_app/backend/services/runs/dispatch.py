"""Dispatching a new run: a QUEUED row and its job, local or HPC alike.

The row and its ``run`` job are inserted in one commit, keyed on the project so a
project's runs and clone never overlap. A submission failure surfaces as a FAILED or
CRASHED run once the job executes, never here.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from pypsa_app.backend import jobs
from pypsa_app.backend.errors import (
    ConflictError,
    PublishPendingError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.models import (
    ComputeBackendRow,
    Project,
    ProjectRole,
    Run,
    RunStatus,
)
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.configs.resolve import resolve_revision
from pypsa_app.backend.services.configs.service import revision_for_run
from pypsa_app.backend.services.metering import admit, run_meter
from pypsa_app.backend.services.projects.publish import ensure_current
from pypsa_app.backend.services.runs.backends import (
    get_user_backends,
    select_backend,
)
from pypsa_app.backend.services.runs.callback import check_callback_domain
from pypsa_app.backend.services.runs.compute.resolve import resolve_backend
from pypsa_app.backend.workdir.paths import WorkflowNotReadyError, has_workflow
from pypsa_app.backend.workdir.tree import read_workflow_layout
from runner.snakemake_args import SnakemakeArgsError, parse_client_args

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Config, ConfigRevision, StudyRun, User
    from pypsa_app.backend.services.access.policy import Access
    from pypsa_app.backend.services.configs.service import AuthorKind

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RunCreateParams:
    """The run-creation inputs shared by the human and agent creation routes."""

    workflow: str
    config: Config
    author_kind: AuthorKind = "user"
    snakemake_args: list[str] | None = None
    callback_url: str | None = None
    agent_session_id: uuid.UUID | None = None
    # A pre-minted id, for a caller that writes files keyed by it before dispatch.
    run_id: uuid.UUID | None = None
    # Inserted in the run's own commit, so a run never exists without its row.
    study_run: StudyRun | None = None


def refuse_unpublished(db: Session, project: Project) -> None:
    """Refuse while an earlier run's changes are not in the bucket yet."""
    unpublished = db.scalar(
        select(Run.id)
        .where(Run.project_id == project.id, Run.published.is_(False))
        .order_by(Run.created_at)
        .limit(1)
    )
    if unpublished is not None:
        msg = "an earlier run's changes are not published yet, try again shortly"
        raise PublishPendingError(msg, unpublished)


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
    ``project.workflow_url`` for a provisioned one (its cloned workflow).
    The human route picks a backend by id, the assistant by name. The EDITOR
    gate runs first, so a viewer is refused before any 409 or 422.
    """
    require(access, ProjectRole.EDITOR)
    user, project = access.user, access.project
    refuse_unpublished(db, project)
    backend = select_backend(
        get_user_backends(user, db), backend_id=backend_id, name=backend_name
    )

    # An inactive or unbuildable row still selects, so refuse it before any row insert.
    resolve_backend(backend)

    if project.path is not None:
        if not has_workflow(project):
            msg = f"project directory unavailable: {project.path}"
            raise ConflictError(msg)
        return backend, project.path

    # A snapshot is the source of truth, so a cold workdir is rebuilt before the run.
    restorable = (
        project.snapshot_version is not None and project.workflow_sha is not None
    )
    if project.workflow_url is None or not (restorable or has_workflow(project)):
        raise WorkflowNotReadyError
    return backend, project.workflow_url


def _insert_run(
    db: Session,
    *,
    user: User,
    project: Project,
    backend: ComputeBackendRow,
    params: RunCreateParams,
    revision: ConfigRevision,
    keep: list[str],
) -> Run:
    """Blocking insert of the QUEUED row and its job, refusing while unpublished under
    the project row lock."""
    db.scalar(select(Project.id).where(Project.id == project.id).with_for_update())
    try:
        refuse_unpublished(db, project)
    except PublishPendingError:
        db.rollback()
        raise
    run = Run(
        id=params.run_id or uuid.uuid4(),
        backend_id=backend.id,
        project_id=project.id,
        user_id=user.id,
        agent_session_id=params.agent_session_id,
        workflow=params.workflow,
        configfile=params.config.name,
        config_revision_id=revision.id,
        snakemake_args=params.snakemake_args,
        keep=keep,
        callback_url=params.callback_url,
        status=RunStatus.QUEUED,
        study_id=params.study_run.study_id if params.study_run else None,
    )
    db.add(run)
    if params.study_run is not None:
        db.add(params.study_run)
    jobs.enqueue(db, "run", run.id, group_key=f"project:{project.id}")
    db.commit()
    db.refresh(run, ["backend", "agent_session"])
    return run


def _pin_revision(
    db: Session, access: Access, params: RunCreateParams
) -> ConfigRevision:
    """The revision the run pins, cut from the config's draft when it changed."""
    revision = revision_for_run(db, access, params.config, params.author_kind)
    resolve_revision(db, revision)
    return revision


async def ensure_workdir(project: Project) -> None:
    """Restore a cold workdir from its snapshot before anything reads it."""
    if has_workflow(project):
        return
    try:
        await run_in_threadpool(ensure_current, project.id)
    except Exception as exc:
        logger.exception(
            "Restoring the workdir failed", extra={"project_id": str(project.id)}
        )
        msg = "The project's workdir could not be restored, try again shortly."
        raise UnavailableError(msg) from exc
    # It may return without restoring, so a later layout read can be empty.
    if not has_workflow(project):
        raise WorkflowNotReadyError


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
    await run_in_threadpool(admit, db, user, run_meter(backend))
    # Before any other side effect, so a malformed flag refuses cleanly.
    try:
        parse_client_args(params.snakemake_args)
    except SnakemakeArgsError as e:
        raise UnprocessableError(str(e)) from e
    check_callback_domain(params.callback_url)
    # The layout and config resolution below read the workdir, which may be cold.
    await ensure_workdir(project)
    # Read before the row exists, so a malformed file refuses the create.
    layout = await run_in_threadpool(read_workflow_layout, project)
    keep = layout.keep if layout is not None else []

    # Resolved once so a broken chain or a missing sha refuses before the row exists.
    revision = await run_in_threadpool(_pin_revision, db, access, params)

    run = await run_in_threadpool(
        _insert_run,
        db,
        user=user,
        project=project,
        backend=backend,
        params=params,
        revision=revision,
        keep=keep,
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
