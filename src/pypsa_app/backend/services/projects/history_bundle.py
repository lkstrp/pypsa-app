"""Download a project's git history as one bundle."""

from __future__ import annotations

import os
import tempfile
from typing import TYPE_CHECKING, BinaryIO

from starlette.responses import StreamingResponse

from knowledge import KnowledgeError
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import Project
from pypsa_app.backend.services.projects.history import refuse_half_rebuilt
from pypsa_app.backend.services.projects.project import current_workflow
from pypsa_app.backend.services.projects.publish import history_lock
from pypsa_app.backend.services.projects.template import is_unfilled, manifest_pin
from pypsa_app.backend.workdir import history
from pypsa_app.backend.workdir.paths import (
    has_git,
    is_cold,
    not_ready_error,
    require_git,
)

if TYPE_CHECKING:
    import uuid
    from collections.abc import Iterator
    from pathlib import Path

MEDIA_TYPE = "application/x-git-bundle"
_CHUNK_BYTES = 1 << 20


def bundle_response(project_id: uuid.UUID, *, scratch_dir: Path) -> StreamingResponse:
    """Return the project's history as a git bundle download, built fresh.

    Changes not committed yet are left out. Raises `NotFoundError` for a project
    without history, `WorkflowNotReadyError` for a cold workdir and
    `UnavailableError` for a half rebuilt one. Takes the history lock, so no
    transaction may be open around the call.
    """
    scratch_dir.mkdir(parents=True, exist_ok=True)
    # Nameless, so it is gone once closed, however the response ends.
    out = tempfile.TemporaryFile(dir=scratch_dir)  # noqa: SIM115 - _chunks closes it
    try:
        branch = _write_bundle(project_id, out)
        size = out.seek(0, os.SEEK_END)
        out.seek(0)
    except Exception:
        out.close()
        raise
    filename = f"{branch.replace('/', '-')}.bundle"
    return StreamingResponse(
        _chunks(out),
        media_type=MEDIA_TYPE,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Content-Length": str(size),
            "X-Content-Type-Options": "nosniff",
        },
    )


def _chunks(file: BinaryIO) -> Iterator[bytes]:
    with file:
        while chunk := file.read(_CHUNK_BYTES):
            yield chunk


def _write_bundle(project_id: uuid.UUID, out: BinaryIO) -> str:
    """Write the bundle to `out` and return the branch it carries."""
    with history_lock(project_id):
        project = _project_with_history(project_id)
        if not history.write_bundle(project, _pin(project), out):
            raise _no_history()
    return history.branch_name(project)


def _project_with_history(project_id: uuid.UUID) -> Project:
    with new_session() as db:
        project = db.get(Project, project_id)
    if project is None:
        msg = "Project not found"
        raise NotFoundError(msg)
    if is_unfilled(project):
        msg = "This project has no history yet: its source has not been filled in"
        raise NotFoundError(msg)
    refuse_half_rebuilt(project)
    if is_cold(project):
        raise not_ready_error(project)
    if project.path is not None:
        require_git(project)
    if not has_git(project):
        raise _no_history()
    return project


def _no_history() -> NotFoundError:
    msg = "This project has no history"
    return NotFoundError(msg)


def _pin(project: Project) -> str | None:
    """Return the upstream commit the project is pinned at, None without a model."""
    if project.source_state is not None:
        return current_workflow(project).sha
    if project.model_id is None:
        return None
    # The HEAD of a registered folder may be a commit upstream lacks.
    try:
        return manifest_pin(project.model_id)[1]
    except KnowledgeError:
        return None
