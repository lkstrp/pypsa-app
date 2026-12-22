"""Publish each packed registry model tree once, as its pinned template.

Nothing here calls a git host.
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from knowledge import Registry
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import ConflictError
from pypsa_app.backend.models import Project, StoreSnapshot, WorkflowTemplate
from pypsa_app.backend.services.projects.project import add_template_holder
from pypsa_app.backend.services.projects.publish import _publish, workdir_lock
from pypsa_app.backend.services.projects.template import manifest_pin
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.git import head_sha_at
from pypsa_app.backend.workdir.paths import project_dir
from runner.plugin.pypsa_app_snapshot import Producer

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


class TemplateMismatchError(ConflictError):
    """The packed tree is not at the commit the model manifest pins."""


def registry_model_ids() -> tuple[str, ...]:
    return Registry.open(settings.knowledge_path).ids()


def _packed_dir(model_id: str) -> Path | None:
    root = settings.app.templates_dir
    if not root:
        return None
    path = Path(root) / model_id
    return path if path.is_dir() else None


def _find(db: Session, model_id: str, commit: str) -> WorkflowTemplate | None:
    return db.scalar(
        select(WorkflowTemplate).where(
            WorkflowTemplate.model_id == model_id, WorkflowTemplate.commit == commit
        )
    )


def _insert(model_id: str, commit: str, pinned_ref: str) -> WorkflowTemplate:
    """Return the pair's template row, inserting it with its holder when absent."""
    with new_session() as db:
        holder = add_template_holder(db, model_id, commit)
        row = WorkflowTemplate(
            model_id=model_id,
            commit=commit,
            pinned_ref=pinned_ref,
            project_id=holder.id,
        )
        db.add(row)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            existing = _find(db, model_id, commit)
            if existing is None:
                raise
            return existing
        db.refresh(row)
        db.expunge(row)
        return row


def publish_template(model_id: str) -> WorkflowTemplate | None:
    """Publish `model_id`'s packed tree as its template, once.

    None when no tree is packed. Raises `TemplateMismatchError` when the packed
    commit is not the manifest's. A template that already has its version is
    returned as is.
    """
    _repository, pinned_ref = manifest_pin(model_id)
    packed = _packed_dir(model_id)
    if packed is None:
        logger.warning("No packed template tree for %s", model_id)
        return None
    commit = head_sha_at(packed, trusted=True)
    if commit is None:
        msg = f"packed tree of {model_id!r} at {packed} has a HEAD that cannot be read"
        raise TemplateMismatchError(msg)
    if commit != pinned_ref:
        msg = (
            f"packed tree of {model_id!r} is at {commit}, "
            f"the manifest pins {pinned_ref}"
        )
        raise TemplateMismatchError(msg)

    template = _insert(model_id, commit, pinned_ref)
    with workdir_lock(template.project_id):
        with new_session() as db:
            current = _find(db, model_id, commit)
            if current is not None and current.version is not None:
                db.expunge(current)
                return current
            holder = db.get_one(Project, template.project_id)
            workdir = project_dir(holder)
        if workdir.exists():
            shutil.rmtree(workdir)
        try:
            shutil.copytree(packed, workdir, symlinks=True)
            result = _publish(
                template.project_id,
                workdir,
                Producer(cause="template", pinned_ref=pinned_ref),
                (),
                registered=False,
            )
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        with new_session() as db:
            db.execute(
                update(StoreSnapshot)
                .where(
                    StoreSnapshot.project_id == template.project_id,
                    StoreSnapshot.version == result.version,
                )
                .values(pinned=True)
            )
            db.execute(
                update(WorkflowTemplate)
                .where(WorkflowTemplate.id == template.id)
                .values(version=result.version)
            )
            db.commit()
            row = db.get(WorkflowTemplate, template.id)
            db.expunge(row)
        logger.info(
            "Published template for %s at %s as version %s",
            model_id,
            commit,
            result.version,
        )
        return row


def publish_templates() -> None:
    """Boot hook: publish every registry model's template, logging each failure."""
    for model_id in registry_model_ids():
        try:
            publish_template(model_id)
        except Exception:
            logger.exception("Publishing the template of %s failed", model_id)
