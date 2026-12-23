"""Registry model templates, each a pinned snapshot a project is bound to.

A template is a holder project with no members, owning one published snapshot of
the tree packed into the image, plus a `workflow_templates` row naming the model
and commit. `template_publish` publishes them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import and_, exists, or_, select

from knowledge import Registry
from pypsa_app.backend.models import (
    Project,
    SourceState,
    StoreNamespace,
    StorePointer,
    StoreSnapshot,
    StoreSnapshotEntry,
    WorkflowTemplate,
)
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from sqlalchemy import Select
    from sqlalchemy.orm import Session


def manifest_pin(model_id: str) -> tuple[str, str]:
    """Return the manifest's workflow `repository` and `pinned_ref`."""
    workflow = Registry.open(settings.knowledge_path).manifest(model_id).workflow
    return workflow.repository, workflow.pinned_ref


def published_template(
    db: Session, model_id: str, commit: str
) -> WorkflowTemplate | None:
    """Return the pair's template, only once its snapshot is published."""
    return db.scalar(
        select(WorkflowTemplate).where(
            WorkflowTemplate.model_id == model_id,
            WorkflowTemplate.commit == commit,
            WorkflowTemplate.version.is_not(None),
        )
    )


def bind_template(db: Session, project: Project) -> None:
    """Bind a provisioned project to its model's published template, unfilled.

    Records the template and the manifest's source on the row and writes nothing
    to disk. A model with no published template at the manifest's pinned commit
    leaves the project as it was.
    """
    if project.model_id is None:
        return
    repository, pinned_ref = manifest_pin(project.model_id)
    template = published_template(db, project.model_id, pinned_ref)
    if template is None:
        return
    project.template_id = template.id
    project.workflow_url = repository
    project.workflow_ref = pinned_ref
    project.workflow_sha = template.commit
    project.source_state = SourceState.UNFILLED


def is_unfilled(project: Project) -> bool:
    """Whether the project is bound to a template and holds none of its source yet."""
    return project.source_state == SourceState.UNFILLED


def template_holder_ids() -> Select[tuple[object]]:
    """Select the holder project ids, to exclude from listings and sweeps."""
    return select(WorkflowTemplate.project_id)


def template_has_path(db: Session, template: WorkflowTemplate, path: str) -> bool:
    """Say whether `path` is a row of the template or a directory above one."""
    snapshot_id = db.scalar(
        select(StoreSnapshot.id).where(
            StoreSnapshot.project_id == template.project_id,
            StoreSnapshot.version == template.version,
        )
    )
    if snapshot_id is None:
        return False
    prefix = path.rstrip("/") + "/"
    in_files = and_(
        StorePointer.namespace == StoreNamespace.SNAPSHOT,
        StorePointer.snapshot_id == snapshot_id,
        or_(
            StorePointer.key == path,
            StorePointer.key.startswith(prefix, autoescape=True),
        ),
    )
    in_entries = and_(
        StoreSnapshotEntry.snapshot_id == snapshot_id,
        or_(
            StoreSnapshotEntry.path == path,
            StoreSnapshotEntry.path.startswith(prefix, autoescape=True),
        ),
    )
    return bool(db.scalar(select(exists().where(in_files)))) or bool(
        db.scalar(select(exists().where(in_entries)))
    )
