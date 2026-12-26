"""A project's workdir: one file for services, and the upload."""

from __future__ import annotations

import asyncio
import functools
from typing import TYPE_CHECKING

from pypsa_app.backend.bucket import bucket
from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import ProjectRole, SnapshotCause, WorkdirWrite
from pypsa_app.backend.schemas.project import (
    WorkdirEntryResponse,
)
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.projects import files
from pypsa_app.backend.services.projects.publish import request_publish
from pypsa_app.backend.services.projects.source import ensure_source
from pypsa_app.backend.services.projects.template import is_unfilled
from pypsa_app.backend.services.runs.live import require_workdir_writable
from pypsa_app.backend.utils.uploads import max_upload_bytes
from pypsa_app.backend.workdir import tree
from pypsa_app.backend.workdir.tree import (
    open_workdir_file,
    resolve_visible,
    resolve_workdir_file,
)
from pypsa_app.backend.workdir.verified import FileChangedError

if TYPE_CHECKING:
    import uuid
    from collections.abc import Iterable
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.services.access.policy import Access
    from pypsa_app.backend.workdir.tree import WorkdirEntry


def _entry_response(entry: WorkdirEntry) -> WorkdirEntryResponse:
    return WorkdirEntryResponse(
        name=entry.name, path=entry.path, kind=entry.kind, size=entry.size
    )


def _refuse_escape(project: Project, path: str) -> None:
    """Raise `ForbiddenError` for a path that leaves the workdir.

    The door would answer it as `missing`, turning a 403 into a 404.
    """
    resolve_visible(project, path, must_exist=False)


async def workdir_file(db: Session, project: Project, path: str) -> Path:
    """Return the workdir file at `path`, a lazy link fetched into the hub tier first.

    Goes through the door for every path: a file already on the hub is served as is,
    also while a run is live. Raises a `FileStateError` for a file the hub cannot
    serve.
    """
    await asyncio.to_thread(_refuse_escape, project, path)
    state = await files.materialize_file(db, project, path)
    files.raise_unless_servable(project, state)
    return await asyncio.to_thread(
        functools.partial(resolve_workdir_file, project, path)
    )


def read_workdir_file(project: Project, path: str, limit: int) -> bytes:
    """Up to `limit` bytes of the visible workdir file at `path`."""
    try:
        with open_workdir_file(project, path) as handle:
            return handle.read(limit)
    except FileChangedError as e:
        msg = f"Could not read {path!r}: {e}"
        raise UnprocessableError(msg) from e


def _write(
    db: Session,
    access: Access,
    path: str,
    chunks: Iterable[bytes],
    *,
    cause: str,
    turn_id: uuid.UUID | None = None,
) -> WorkdirEntryResponse:
    require(access, ProjectRole.EDITOR)
    project = access.project
    if is_unfilled(project):
        ensure_source(project.id)
        db.refresh(project)
    require_workdir_writable(db, project)
    # An upload shares its bytes with the snapshot via the tier; a write stays a file.
    entry = tree.write_workdir_file(
        project,
        path,
        chunks,
        max_upload_bytes(),
        tiered=cause == "upload" and bucket() is not None,
    )
    request_publish(db, project.id, cause=cause)
    db.add(
        WorkdirWrite(
            project_id=project.id,
            path=entry.path,
            user_id=access.user.id,
            message_id=turn_id,
            cause=SnapshotCause(cause),
        )
    )
    db.commit()
    return _entry_response(entry)


def upload_workdir_file(
    db: Session, access: Access, path: str, chunks: Iterable[bytes]
) -> WorkdirEntryResponse:
    """Stream `chunks` to the workdir-relative `path` under the upload size limit."""
    return _write(db, access, path, chunks, cause="upload")


def write_workdir_file(
    db: Session,
    access: Access,
    path: str,
    content: str,
    *,
    turn_id: uuid.UUID | None = None,
) -> WorkdirEntryResponse:
    """Write `content` to the workdir-relative `path` under the upload size limit.

    `turn_id` is the reply that writes it, None for the user.
    """
    return _write(db, access, path, [content.encode()], cause="write", turn_id=turn_id)
