"""The project root, the app-owned dir and the files the app keeps under it."""

from __future__ import annotations

import json
import logging
import shutil
import uuid
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from pypsa_app.backend.bucket import bucket
from pypsa_app.backend.bucket.tiered import TieredStore
from pypsa_app.backend.errors import ConflictError, ErrorCode, NotFoundError
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.record import (
    RECORD_SUFFIX,
)
from runner import APP_DIR
from runner.contentstore import DirectoryStore, Store
from runner.sitetier import tier_root

if TYPE_CHECKING:
    from pypsa_app.backend.models import Project

logger = logging.getLogger(__name__)


class WorkflowNotReadyError(ConflictError):
    """A request needs the workflow checkout, which is not ready yet."""

    code = ErrorCode.WORKFLOW_NOT_READY

    def __init__(self, detail: str) -> None:
        super().__init__(detail)


def project_dir(project: Project) -> Path:
    """Return the workdir root for a project. Pure path math, no I/O.

    A registered project resolves to its own directory, a provisioned one to the
    id-keyed dir under projects_path.
    """
    if project.path is not None:
        return Path(project.path)
    return settings.projects_path / str(project.id)


def projects_dir() -> Path:
    """Return the root the provisioned project workdirs live under.

    It is not created here.
    """
    return settings.projects_path


def pixi_store_dir() -> Path:
    """Return the local-mode pixi directory (not created here).

    It is dot-prefixed so it never collides with a project dir.
    """
    return settings.projects_path / ".pixi"


def store_dir() -> Path:
    """Return the content store root (not created here)."""
    return settings.store_path


def local_store() -> DirectoryStore:
    """Return the hub's local tier under `store_dir()`."""
    return DirectoryStore(Path(tier_root(str(store_dir()))))


def content_store() -> Store:
    """Return the hub's content-addressed store.

    It is tiered over the bucket when one is set.
    """
    local = local_store()
    shared = bucket()
    return local if shared is None else TieredStore(local, shared)


def workdir_locks_dir() -> Path:
    """Return the dir of the per-project lock files on sqlite.

    It is not created here.
    """
    return settings.projects_path / ".locks"


def is_checkout(path: Path) -> bool:
    """Return True when `path` holds a git checkout.

    It is keyed on `.git/HEAD` since a VM leaves an empty `.git`.
    """
    return (path / ".git" / "HEAD").is_file()


def has_workflow(project: Project) -> bool:
    """Return True when the workflow checkout is ready to run from.

    A provisioned one also needs its sha.
    """
    return is_checkout(project_dir(project)) and (
        project.path is not None or project.workflow_sha is not None
    )


def has_source(project: Project) -> bool:
    """Return True when the project has, or is promised, a workflow source."""
    return (
        project.path is not None
        or project.source_state is not None
        or project.workflow_sha is not None
    )


def is_cold(project: Project) -> bool:
    """Whether the project's workflow is in its snapshot but not on disk."""
    return (
        project.snapshot_version is not None
        and has_source(project)
        and not has_workflow(project)
    )


def no_source_detail(project: Project) -> str:
    """Return the sentence for a project that can never get a workflow source."""
    if settings.store_bucket_enabled:
        if project.model_id is not None:
            return (
                "This project has no workflow source. Its model "
                f"{project.model_id} had no workflow template when the project was "
                "created. Create a new project once the template is published."
            )
        return (
            "This project has no workflow source. "
            "Create a project for a registered model."
        )
    return (
        "This project has no workflow source. Register a checkout of the workflow "
        "as a project to edit or run it."
    )


def not_ready_error(project: Project) -> WorkflowNotReadyError:
    """Return the error saying why the project's workflow checkout is not usable."""
    if project.path is not None:
        detail = "The project directory is unavailable."
    elif not has_source(project):
        detail = no_source_detail(project)
    elif project.source_state == "unfilled":
        detail = "The project's source appears once a workflow file is read or changed."
    else:
        detail = "The project's workflow source is recorded but not on disk."
    return WorkflowNotReadyError(detail)


UPLOADS_DIR = "networks"


# `.pypsa-app/` and `*.record/` are directory-anchored, and `.script-*` hides the script
# runner's temp files.
EXCLUDE_LINES = (f"{APP_DIR}/", f"*{RECORD_SUFFIX}/", ".script-*")


def exclude_app_dir(path: Path, *, best_effort: bool = False) -> None:
    """Keep `.pypsa-app/` and the script runner's temp files out of git status.

    Idempotent.

    Uses `.git/info/exclude` since `.gitignore` is the checkout's own, and a write
    failure is logged.
    """
    info = path / ".git" / "info"
    exclude = info / "exclude"
    try:
        current = exclude.read_text() if exclude.exists() else ""
        existing = {line.strip() for line in current.splitlines()}
        missing = [line for line in EXCLUDE_LINES if line not in existing]
        if not missing:
            return
        info.mkdir(parents=True, exist_ok=True)
        separator = "" if current == "" or current.endswith("\n") else "\n"
        with exclude.open("a") as handle:
            handle.write(separator + "".join(f"{line}\n" for line in missing))
    except OSError:
        if not best_effort:
            raise
        logger.warning("Could not write %s", exclude, exc_info=True)


# Machine-local snapshot bookkeeping inside the app dir, never published.
SNAPSHOT_STATE_DIR = f"{APP_DIR}/state"


def snapshot_marker(workdir: Path) -> Path:
    """Return the file naming the snapshot version.

    It is the version `workdir` was last materialised at.
    """
    return workdir / SNAPSHOT_STATE_DIR / "snapshot.json"


def rebuild_marker(workdir: Path) -> Path:
    """Return the file that is there while a rebuild from a snapshot is unfinished.

    git's HEAD is then ahead of the files, so what differs from it is no change.
    """
    return workdir / SNAPSHOT_STATE_DIR / "rebuilding"


def unrestored_links_file(workdir: Path) -> Path:
    """Return the file naming the tracked links the last rebuild left different."""
    return workdir / SNAPSHOT_STATE_DIR / "unrestored-links.json"


def is_half_rebuilt(project: Project) -> bool:
    """Whether a rebuild of the workdir stopped before its files were in place."""
    # A fork copies the marker along but has no snapshot of its own to finish.
    return (
        project.snapshot_version is not None
        and rebuild_marker(project_dir(project)).exists()
    )


def app_dir(project: Project) -> Path:
    """Return the app-owned dir inside the checkout. Pure path math, no I/O."""
    return project_dir(project) / APP_DIR


def app_dir_file(project: Project, rel_path: str) -> Path | None:
    """Return the file a workdir-relative key under the app dir names.

    The result is None when the key is not under it.

    Raises NotFoundError when the key is missing or resolves outside the app dir.
    """
    parts = PurePosixPath(rel_path).parts
    if parts[:1] != (APP_DIR,) or len(parts) == 1:
        return None
    root = app_dir(project).resolve()
    path = (project_dir(project) / rel_path).resolve()
    if ".." in parts or not path.is_relative_to(root) or not path.is_file():
        msg = f"No app file at {rel_path}"
        raise NotFoundError(msg)
    return path


_IDENTITY_NAME = "project.json"


def read_project_identity(path: Path) -> uuid.UUID | None:
    """Return the project id the directory at `path` claims.

    It is returned if it claims a well-formed one.
    """
    identity = path / APP_DIR / _IDENTITY_NAME
    try:
        stored = json.loads(identity.read_text())["project_id"]
        return uuid.UUID(str(stored))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def write_project_identity(project: Project) -> None:
    """Stamp the directory with the project it belongs to, overwriting a stale id."""
    path = app_dir(project)
    path.mkdir(parents=True, exist_ok=True)
    (path / _IDENTITY_NAME).write_text(json.dumps({"project_id": str(project.id)}))


def ensure_app_dir(project: Project) -> Path:
    """Create the app-owned dir with its identity file and return it."""
    path = app_dir(project)
    path.mkdir(parents=True, exist_ok=True)
    if not (path / _IDENTITY_NAME).exists():
        write_project_identity(project)
    return path


def sessions_dir(project: Project) -> Path:
    """Return the dir holding every agent session's dir. Pure path math, no I/O."""
    return app_dir(project) / "sessions"


def session_dir(project: Project, session_id: uuid.UUID) -> Path:
    """Return an agent session's dir under the app-owned tree.

    Pure path math, no I/O.
    """
    return sessions_dir(project) / str(session_id)


def create_session_dir(project: Project, session_id: uuid.UUID) -> Path:
    """Create a session's dir and return it, with no source gate."""
    ensure_app_dir(project)
    path = session_dir(project, session_id)
    path.mkdir(parents=True, exist_ok=True)
    return path


SESSION_RUNS_DIR = "runs"


def study_run_configfile(session_id: uuid.UUID, run_id: uuid.UUID) -> str:
    """Return the workdir-relative path of a study run's folded config."""
    return f"{APP_DIR}/sessions/{session_id}/{SESSION_RUNS_DIR}/{run_id}/config.yaml"


def is_study_run_configfile(rel_path: str) -> bool:
    """Whether a workdir-relative key has the shape `study_run_configfile` builds."""
    match PurePosixPath(rel_path).parts:
        case (app, "sessions", session, runs, run, "config.yaml"):
            return (
                app == APP_DIR
                and runs == SESSION_RUNS_DIR
                and ".." not in (session, run)
            )
        case _:
            return False


def study_run_config_file(
    project: Project, session_id: uuid.UUID, run_id: uuid.UUID
) -> Path:
    """Return the path a study run's folded config writes to.

    Its dir is created, gated on the checkout.
    """
    if not has_workflow(project):
        raise not_ready_error(project)
    sdir = create_session_dir(project, session_id)
    path = sdir / SESSION_RUNS_DIR / str(run_id)
    path.mkdir(parents=True, exist_ok=True)
    return path / "config.yaml"


SESSION_REVIEW_DIR = "review"


def study_review_configfile(session_id: uuid.UUID) -> str:
    """Return the workdir-relative path of the folded config.

    It is the one a bundle review dry-runs.
    """
    return f"{APP_DIR}/sessions/{session_id}/{SESSION_REVIEW_DIR}/config.yaml"


def study_review_config_file(project: Project, session_id: uuid.UUID) -> Path:
    """Return the path a review's folded config writes to.

    Its dir is created, gated on the checkout.
    """
    if not has_workflow(project):
        raise not_ready_error(project)
    sdir = create_session_dir(project, session_id)
    path = sdir / SESSION_REVIEW_DIR
    path.mkdir(parents=True, exist_ok=True)
    return path / "config.yaml"


def delete_project_files(root: Path, *, registered: bool) -> None:
    """Remove the app's files for a deleted project, sparing a registered dir."""
    shutil.rmtree(root / APP_DIR, ignore_errors=True)
    if not registered:
        shutil.rmtree(root, ignore_errors=True)
