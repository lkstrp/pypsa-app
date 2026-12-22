"""Fill a template-bound project with its workflow source, once and whole."""

from __future__ import annotations

import asyncio
import logging
import shutil
from typing import TYPE_CHECKING

from sqlalchemy import exists, select, update

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    MessageStatus,
    Project,
    ProjectRole,
    SnapshotCause,
    SourceState,
    StorePublishRequest,
    StoreSnapshot,
    WorkflowTemplate,
)
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.projects.publish import (
    _marker_version,
    _materialise_locked,
    _publish,
    _write_marker,
    spend_requests,
    workdir_lock,
)
from pypsa_app.backend.services.projects.template import (
    is_unfilled,
    template_has_path,
)
from pypsa_app.backend.services.store.snapshots import adopt_template
from pypsa_app.backend.services.store.tier import durable_tier
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.errors import sanitize_error
from pypsa_app.backend.workdir.git import anchor_ref, snapshot_tree, turn_base_ref
from pypsa_app.backend.workdir.paths import (
    APP_DIR,
    SNAPSHOT_STATE_DIR,
    exclude_app_dir,
    project_dir,
)
from runner.plugin.pypsa_app_snapshot import Producer

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.access.policy import Access

logger = logging.getLogger(__name__)

_ERROR_LIMIT = 500


class SourceUnavailableError(UnavailableError):
    """The fill of a project's workflow source failed."""

    def __init__(self, cause: str) -> None:
        super().__init__(
            f"The project's workflow source could not be prepared: {cause}"
        )


def _wants_fill(project: Project | None) -> bool:
    return (
        project is not None
        and settings.store_bucket_enabled
        and project.path is None
        and is_unfilled(project)
    )


def ensure_source(project_id: uuid.UUID) -> bool:
    """Fill the project's source from its template, True when this call did.

    A project that is not unfilled takes no lock. Callers hold neither the workdir
    lock nor a project row lock, and refresh their `Project` afterwards. A failure
    is recorded on the project, leaves it unfilled for a later call to retry and
    raises `SourceUnavailableError`.
    """
    with new_session() as db:
        if not _wants_fill(db.get(Project, project_id)):
            return False
    try:
        with workdir_lock(project_id):
            return _fill_locked(project_id)
    except Exception as exc:
        logger.exception(
            "Filling the source failed", extra={"project_id": str(project_id)}
        )
        cause = sanitize_error(exc)
        with new_session() as db:
            db.execute(
                update(Project)
                .where(Project.id == project_id)
                .values(workflow_error=cause[:_ERROR_LIMIT])
            )
            db.commit()
        raise SourceUnavailableError(cause) from exc


def prepare_source(_db: Session, access: Access) -> bool:
    """Run `ensure_source` for an editor of the project."""
    require(access, ProjectRole.EDITOR)
    return ensure_source(access.project.id)


async def aensure_source(project_id: uuid.UUID) -> bool:
    """Run `ensure_source` off the event loop."""
    return await asyncio.to_thread(ensure_source, project_id)


def ensure_source_for_paths(
    db: Session, project: Project, paths: Sequence[str]
) -> bool:
    """Fill the project when it is unfilled and the template has one of `paths`."""
    if not _wants_fill(project) or project.template_id is None:
        return False
    template = db.get(WorkflowTemplate, project.template_id)
    if template is None or not any(template_has_path(db, template, p) for p in paths):
        return False
    return ensure_source(project.id)


def _holds_work(workdir: Path) -> bool:
    """Whether the workdir holds anything beyond the app dir."""
    return any(child.name != APP_DIR for child in workdir.iterdir())


def _fill_locked(project_id: uuid.UUID) -> bool:
    with new_session() as db:
        project = db.get(Project, project_id)
        if project is None or not _wants_fill(project):
            return False
        template = (
            db.get(WorkflowTemplate, project.template_id)
            if project.template_id is not None
            else None
        )
        workdir = project_dir(project)
        # A template snapshot on an unfilled project is a failed fill.
        retry = _has_template_snapshot(db, project_id)
        has_snapshot = project.snapshot_version is not None
    tier = durable_tier()
    if not has_snapshot:
        # A fork copies its source's marker and walk state, which are not its own.
        shutil.rmtree(workdir / SNAPSHOT_STATE_DIR, ignore_errors=True)
    # What the open requests cover is published here, so spend them too.
    requests = _open_requests(project_id)
    if workdir.is_dir() and (has_snapshot or requests or _holds_work(workdir)):
        # Edits made before the fill become rows the fill keeps.
        result = _publish(
            project_id, workdir, Producer(cause="write"), (), registered=False
        )
        if result.version is not None and not result.merged:
            _write_marker(workdir, result.version)
    spend_requests(requests)
    with new_session() as db:
        if retry:
            version = db.get_one(Project, project_id).snapshot_version
        elif template is None:
            msg = "the project's template no longer exists"
            raise RuntimeError(msg)
        else:
            if _marker_version(workdir) is None:
                # Version 0 names no snapshot. Without it a publish after a failed
                # fill diffs against the template and deletes its rows.
                _write_marker(workdir, 0)
            version = adopt_template(db, tier, project_id, template)
    # Keeps unpublished files, such as the app dir's own, and edits made meanwhile.
    _materialise_locked(project_id, tier, workdir, None, None, filling=True)
    if _marker_version(workdir) != version:
        msg = "the workdir could not be brought to the template snapshot"
        raise RuntimeError(msg)
    exclude_app_dir(workdir, best_effort=True)
    # Before the commit below, as a waiting writer edits once the project is filled.
    _anchor_turn_bases(project_id)
    with new_session() as db:
        db.execute(
            update(Project)
            .where(Project.id == project_id)
            .values(source_state=SourceState.FILLED, workflow_error=None)
        )
        db.commit()
    logger.info(
        "Filled the project source",
        extra={"project_id": str(project_id), "version": version},
    )
    return True


def supersede_template(db: Session, project: Project) -> None:
    """Mark the template snapshot of a failed fill as held by the workdir.

    A project detached from its template keeps that snapshot. Without the marker a
    sync would restore it over the clone. The caller holds the workdir lock.
    """
    version = project.snapshot_version
    if version is not None and _has_template_snapshot(db, project.id):
        _write_marker(project_dir(project), version)


def _anchor_turn_bases(project_id: uuid.UUID) -> None:
    """Make the filled tree the base of every running turn, so Undo can restore it.

    A turn that started unfilled took no base. Without one Undo leaves the files.
    """
    try:
        with new_session() as db:
            running = db.scalars(
                select(AgentMessage.id)
                .join(AgentSession, AgentMessage.session_id == AgentSession.id)
                .where(
                    AgentSession.project_id == project_id,
                    AgentMessage.status == MessageStatus.STREAMING,
                )
            ).all()
            if not running:
                return
            project = db.get_one(Project, project_id)
            tree = snapshot_tree(project)
            for message_id in running:
                anchor_ref(project, turn_base_ref(message_id), tree)
    except Exception:
        logger.warning(
            "Failed to anchor the running turns' base",
            extra={"project_id": str(project_id)},
            exc_info=True,
        )


def _open_requests(project_id: uuid.UUID) -> list[StorePublishRequest]:
    with new_session() as db:
        return list(
            db.scalars(
                select(StorePublishRequest).where(
                    StorePublishRequest.project_id == project_id
                )
            )
        )


def _has_template_snapshot(db: Session, project_id: uuid.UUID) -> bool:
    return bool(
        db.scalar(
            select(
                exists().where(
                    StoreSnapshot.project_id == project_id,
                    StoreSnapshot.cause == SnapshotCause.TEMPLATE,
                )
            )
        )
    )
