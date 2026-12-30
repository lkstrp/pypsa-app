"""The local-mode doors: open a folder or one network file as a project."""

from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from pypsa_app.backend.errors import (
    DomainError,
    ForbiddenError,
    NotFoundError,
    UnprocessableError,
)
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import Project, Run, RunDelivery
from pypsa_app.backend.schemas.project import DirectoryEntry, DirectoryListingResponse
from pypsa_app.backend.services.networks.scan import enqueue_reconcile
from pypsa_app.backend.services.projects.delete import drop_project
from pypsa_app.backend.services.projects.members import ensure_owner
from pypsa_app.backend.services.projects.project import create_project
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir import git as workdir_git
from pypsa_app.backend.workdir import uploads as workdir_uploads
from pypsa_app.backend.workdir.folders import (
    folder_identity,
    inside_repository,
    is_folder,
    refusal,
    resolve_folder,
    same_folder,
)
from pypsa_app.backend.workdir.paths import (
    exclude_app_dir,
    is_checkout,
    project_dir,
    read_project_identity,
    write_project_identity,
)
from pypsa_app.backend.workdir.record import (
    ACCEPTED_SOURCE_SUFFIXES,
    SUPPORTED_SOURCE_SUFFIXES,
)
from pypsa_app.backend.workflows.selection import model_for_repo_url

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import User

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FolderOpening:
    """What opening a folder would do."""

    path: Path
    kind: Literal["refused", "known", "checkout", "plain"]
    reason: str | None
    inside_repository: bool


def inspect_folder(db: Session, path: str | Path) -> FolderOpening:
    """Return what opening the folder at `path` would do, writing nothing."""
    path = Path(path)
    if not path.is_absolute():
        return FolderOpening(
            path, "refused", "path must be absolute", inside_repository=False
        )
    path = resolve_folder(path)
    reason = _refusal(path)
    if reason is not None:
        return FolderOpening(path, "refused", reason, inside_repository=False)
    kind: Literal["known", "checkout", "plain"]
    if _known_project(db, path, read_project_identity(path)) is not None:
        kind = "known"
    elif is_checkout(path, follow_gitfile=True):
        kind = "checkout"
    else:
        kind = "plain"
    return FolderOpening(path, kind, None, inside_repository(path))


def register_project_dir(db: Session, path: str | Path, user: User) -> Project:
    """Open the folder at `path` as a project of `user`, a new one unless known."""
    path = Path(path)
    if not path.is_absolute():
        msg = "path must be absolute"
        raise UnprocessableError(msg)
    path = resolve_folder(path)
    if not is_folder(path):
        msg = f"directory not found: {path.name}"
        raise NotFoundError(msg)
    reason = _refusal(path)
    if reason is not None:
        raise UnprocessableError(reason)

    try:
        project = _open_folder(db, path, user)
    except IntegrityError:
        # Another registration of this folder won, so its row is there now.
        db.rollback()
        project = _open_folder(db, path, user)

    exclude_app_dir(path, best_effort=True, follow_gitfile=True)
    enqueue_reconcile(db, project.id)
    logger.info(
        "Registered project directory",
        extra={"project_id": str(project.id), "path": str(path)},
    )
    return project


def _refusal(path: Path) -> str | None:
    return refusal(path, home=Path.home(), data_dir=settings.data_dir_path)


def _open_folder(db: Session, path: Path, user: User) -> Project:
    claimed = read_project_identity(path)
    project = _known_project(db, path, claimed)
    if project is None:
        # An id no row has stays the folder's, a copy of a known one gets a new one.
        unknown = claimed is not None and db.get(Project, claimed) is None
        return create_project(
            db,
            user,
            path.name,
            path=path,
            project_id=claimed if unknown else None,
            model_id=model_for_repo_url(workdir_git.origin_url(path))
            if is_checkout(path, follow_gitfile=True)
            else None,
        )
    _release_path(db, path, project)
    project.path = str(path)
    project.folder_identity = folder_identity(path)
    ensure_owner(project, user.id)
    _wake_deliveries(db, project)
    db.commit()
    db.refresh(project)
    if claimed != project.id:
        write_project_identity(project)
    return project


def _known_project(
    db: Session, path: Path, claimed: uuid.UUID | None
) -> Project | None:
    """Return the project the folder at `path` already is.

    None for a folder new to the app, which includes a copy of a known one.
    """
    carried = db.get(Project, claimed) if claimed is not None else None
    # Before the path, which another project's folder may have had. A carried id
    # that the original path no longer holds makes this folder the moved one.
    if carried is not None and (
        carried.folder_identity == folder_identity(path)
        or read_project_identity(project_dir(carried)) != claimed
    ):
        return carried
    project = db.scalar(select(Project).where(Project.path == str(path)))
    if project is not None:
        return project
    for other in db.scalars(select(Project).where(Project.path.is_not(None))):
        if other.path is not None and same_folder(Path(other.path), path):
            return other
    # New to the app, or a copy, as the original still carries the id.
    return None


def _release_path(db: Session, path: Path, project: Project) -> None:
    """Take `path` from another project, whose own folder has moved away.

    That one keeps a path that does not exist, so it stays a registered project
    with a missing folder until its folder is opened again.
    """
    for other in db.scalars(select(Project).where(Project.id != project.id)).all():
        held = other.path
        if held is not None and (held == str(path) or same_folder(Path(held), path)):
            other.path = f"{held} (moved {other.id})"
    # The column is unique, so the old holder's row is written first.
    db.flush()


def browse_directory(path: str | None) -> DirectoryListingResponse:
    """List the immediate children of a directory, for picking one in the UI."""
    root = Path(path).expanduser() if path else Path.cwd()
    if not root.is_absolute():
        msg = "path must be absolute"
        raise UnprocessableError(msg)
    if not root.is_dir():
        msg = "Directory not found"
        raise NotFoundError(msg)
    try:
        children = sorted(root.iterdir(), key=lambda child: child.name.lower())
    except OSError as exc:
        msg = "Directory not readable"
        raise ForbiddenError(msg) from exc

    entries = []
    for child in children:
        if child.name.startswith("."):
            continue
        if child.is_dir():
            entries.append(
                DirectoryEntry(
                    name=child.name,
                    path=str(child),
                    kind="dir",
                    is_git_repo=_is_git_repo(child),
                )
            )
        elif child.is_file() and child.suffix.lower() in SUPPORTED_SOURCE_SUFFIXES:
            entries.append(
                DirectoryEntry(name=child.name, path=str(child), kind="file")
            )
    entries.sort(key=lambda entry: entry.kind != "dir")
    parent = str(root.parent) if root.parent != root else None
    return DirectoryListingResponse(path=str(root), parent=parent, entries=entries)


def _is_git_repo(path: Path) -> bool:
    """Whether a directory is a checkout, tolerating one we cannot look into."""
    try:
        return is_checkout(path, follow_gitfile=True)
    except OSError:
        return False


def _wake_deliveries(db: Session, project: Project) -> None:
    """Try the project's waiting deliveries now that its folder is here."""
    waiting = db.scalars(
        select(Run.id).where(
            Run.project_id == project.id, Run.delivery == RunDelivery.PENDING
        )
    )
    for run_id in waiting:
        if queue.open_job(db, "delivery", run_id) is not None:
            queue.enqueue(
                db, "delivery", run_id, group_key=f"project:{project.id}", wake=True
            )


def open_network_file(db: Session, path: str | Path, user: User) -> Project:
    """Open the network file at `path` as a new project, removed if the copy fails."""
    path = Path(path)
    _validate_path(path)
    project = create_project(db, user, path.stem)
    try:
        _stage_copy(project, path)
    except Exception as exc:
        # Read before cleanup: a failed cleanup commit expires the instance.
        project_id = project.id
        # Row first, so a project never outlives its removed directory.
        try:
            drop_project(db, project)
        except Exception:
            logger.warning(
                "Failed to clean up project after failed file open",
                extra={"project_id": str(project_id)},
                exc_info=True,
            )
        if isinstance(exc, OSError):
            msg = f"{path.name} is not a readable network file"
            raise UnprocessableError(msg) from exc
        raise
    enqueue_reconcile(db, project.id)
    return project


def _stage_copy(project: Project, path: Path) -> None:
    """Copy `path` into a staging, never a hardlink to the user's file."""
    upload_id, staged = workdir_uploads.stage_upload(project, path.name)
    try:
        shutil.copy2(path, workdir_uploads.partial_upload_path(staged))
        workdir_uploads.finish_staged_upload(staged)
    except BaseException:
        workdir_uploads.drop_staged_upload(project, upload_id)
        raise


def _validate_path(path: Path) -> None:
    """Refuse anything but an existing network file at an absolute path."""
    if not path.is_absolute():
        msg = "path must be absolute"
        raise UnprocessableError(msg)
    try:
        workdir_uploads.check_ingest_name(path.name)
    except DomainError as exc:
        raise UnprocessableError(exc.detail) from exc
    if path.suffix.lower() not in SUPPORTED_SOURCE_SUFFIXES:
        msg = f"only {ACCEPTED_SOURCE_SUFFIXES} files can be opened"
        raise UnprocessableError(msg)
    if not path.is_file():
        msg = f"File not found: {path}"
        raise NotFoundError(msg)
