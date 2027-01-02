"""The project root, the app-owned dir and the files the app keeps under it."""

from __future__ import annotations

import contextlib
import json
import logging
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from pypsa_app.backend.bucket import bucket
from pypsa_app.backend.bucket.tiered import TieredStore
from pypsa_app.backend.errors import (
    ConflictError,
    ErrorCode,
    NotFoundError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.process.command import GIT_TIMEOUT
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.manifest import (
    RECORD_SUFFIX,
)
from runner import APP_DIR
from runner.contentstore import DirectoryStore, Store
from runner.plugin.pypsa_app_snapshot import GitError, has_repo, head_commit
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


NO_GIT_DETAIL = (
    "This folder has no git repository with a commit. "
    "Runs, diffs, history, undo and forks need one."
)
GIT_UNREADABLE_DETAIL = (
    "The project's git state could not be read, its repository may be damaged."
)


def is_checkout(path: Path, *, follow_gitfile: bool = False) -> bool:
    """Return True when `path` holds a git checkout.

    It is keyed on `.git/HEAD` since a VM leaves an empty `.git`. Pass
    `follow_gitfile` for a registered folder alone, so a linked worktree counts.
    """
    return has_repo(path, follow_gitfile=follow_gitfile)


def folder_present(project: Project) -> bool:
    """Return True when the project's folder is there to read and write.

    An app-owned one is there once its checkout is filled.
    """
    root = project_dir(project)
    if project.path is not None:
        return root.is_dir()
    return is_checkout(root) and project.workflow_sha is not None


def git_problem(project: Project) -> str | None:
    """Return why the project has no git with a commit to build on, None if it has."""
    if project.path is None:
        return None if folder_present(project) else NO_GIT_DETAIL
    root = project_dir(project)
    if not is_checkout(root, follow_gitfile=True):
        return NO_GIT_DETAIL
    try:
        head = head_commit(root, follow_gitfile=True, timeout=GIT_TIMEOUT)
    except subprocess.TimeoutExpired as exc:
        msg = "Reading the project's git state timed out, try again shortly."
        raise UnavailableError(msg) from exc
    except GitError:
        logger.warning(
            "The project's git state could not be read",
            extra={"project_id": str(project.id)},
            exc_info=True,
        )
        return GIT_UNREADABLE_DETAIL
    return None if head is not None else NO_GIT_DETAIL


def has_git(project: Project) -> bool:
    """Return True when the project has git with a commit to build on."""
    return git_problem(project) is None


def require_git(project: Project) -> None:
    """Refuse what needs git with a commit, a missing folder as not ready."""
    problem = git_problem(project)
    if problem is None:
        return
    if not folder_present(project):
        raise not_ready_error(project)
    raise ConflictError(problem)


# Where Snakemake looks for one by default.
_SNAKEFILES = (
    "Snakefile",
    "snakefile",
    "workflow/Snakefile",
    "workflow/snakefile",
)


def has_workflow(project: Project) -> bool:
    """Return True when the workflow files are present, with or without git."""
    if project.path is None:
        return folder_present(project)
    root = project_dir(project)
    return any((root / name).is_file() for name in _SNAKEFILES)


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
        and not folder_present(project)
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


def not_ready_error(project: Project) -> ConflictError:
    """Return the error saying why the project's workflow checkout is not usable.

    A folder without a Snakefile is no `WorkflowNotReadyError`, as waiting for the
    source does not help there.
    """
    if (
        project.path is not None
        and folder_present(project)
        and not has_workflow(project)
    ):
        return ConflictError("The project's folder has no Snakefile.")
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

# Where the runs attached from the Katalog lie.
KATALOG_DIR = "katalog"


# `/katalog/` is anchored so a folder of that name further down stays tracked,
# and `.script-*` hides the script runner's temp files.
EXCLUDE_LINES = (
    f"{APP_DIR}/",
    f"*{RECORD_SUFFIX}/",
    f"/{KATALOG_DIR}/",
    ".script-*",
)

# One folder per run, committed with the config it reads and its record.
RUNS_DIR = "runs"
# The run folders alone, as a workflow may keep files of its own in `runs/`.
RUN_FOLDERS_GLOB = f"{RUNS_DIR}/{'-'.join('?' * n for n in (8, 4, 4, 4, 12))}"

_RUN_CONFIG = "config.yaml"
_RUN_RECORD = "record.yaml"
# What the app writes into a run folder.
RUN_FILES = (_RUN_CONFIG, _RUN_RECORD)


def exclude_app_dir(
    path: Path, *, best_effort: bool = False, follow_gitfile: bool = False
) -> None:
    """Keep the app's own files and the run folders out of git status.

    Idempotent, and nothing happens without a checkout.

    Uses git's `info/exclude` since `.gitignore` is the checkout's own. With
    `best_effort` a failure is logged.
    """
    # `workdir.git` imports this module.
    from pypsa_app.backend.workdir.git import git_path  # noqa: PLC0415

    if not is_checkout(path, follow_gitfile=follow_gitfile):
        return
    exclude = path / ".git" / "info" / "exclude"
    try:
        exclude = git_path(path, "info/exclude")
        info = exclude.parent
        current = exclude.read_text() if exclude.exists() else ""
        existing = {line.strip() for line in current.splitlines()}
        wanted = (*EXCLUDE_LINES, f"/{RUN_FOLDERS_GLOB}/")
        missing = [line for line in wanted if line not in existing]
        if not missing:
            return
        info.mkdir(parents=True, exist_ok=True)
        separator = "" if current == "" or current.endswith("\n") else "\n"
        with exclude.open("a") as handle:
            handle.write(separator + "".join(f"{line}\n" for line in missing))
    except (OSError, UnprocessableError, UnavailableError):
        if not best_effort:
            raise
        logger.warning("Could not write %s", exclude, exc_info=True)


# Machine-local snapshot bookkeeping inside the app dir, never published.
SNAPSHOT_STATE_DIR = f"{APP_DIR}/state"


def run_folder(run_id: uuid.UUID) -> str:
    """Return the project-relative folder of one run."""
    return f"{RUNS_DIR}/{run_id}"


def run_config_path(run_id: uuid.UUID) -> str:
    """Return the project-relative config a run reads."""
    return f"{run_folder(run_id)}/{_RUN_CONFIG}"


def run_record_path(run_id: uuid.UUID) -> str:
    """Return the project-relative record of a run."""
    return f"{run_folder(run_id)}/{_RUN_RECORD}"


_NO_INPUTS_ANYWHERE = (APP_DIR, ".snakemake")
_NO_INPUTS_AT_TOP = ("logs", "benchmarks", KATALOG_DIR)


def holds_no_inputs(folder: str) -> bool:
    """Whether a run reads no data from the folder at project-relative `folder`."""
    name = folder.rsplit("/", 1)[-1]
    return (
        name in _NO_INPUTS_ANYWHERE
        or name.endswith(RECORD_SUFFIX)
        or folder in _NO_INPUTS_AT_TOP
        or (folder.count("/") == 1 and Path(folder).match(RUN_FOLDERS_GLOB))
    )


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


_IDENTITY_NAME = "project.json"
IDENTITY_PATH = f"{APP_DIR}/{_IDENTITY_NAME}"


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


def _make_app_dir(project: Project) -> Path:
    """Create the app-owned dir, never a registered project's folder itself."""
    path = app_dir(project)
    try:
        path.mkdir(parents=project.path is None, exist_ok=True)
    except (FileNotFoundError, NotADirectoryError) as exc:
        msg = "the project folder is missing"
        raise NotFoundError(msg) from exc
    if project.path is not None and not is_checkout(
        Path(project.path), follow_gitfile=True
    ):
        # With no `info/exclude` of its own, so a repository around it sees nothing.
        with contextlib.suppress(FileExistsError), (path / ".gitignore").open("x") as f:
            f.write("*\n")
    return path


def write_project_identity(project: Project) -> None:
    """Stamp the directory with the project it belongs to, overwriting a stale id."""
    path = _make_app_dir(project)
    (path / _IDENTITY_NAME).write_text(json.dumps({"project_id": str(project.id)}))


def ensure_app_dir(project: Project) -> Path:
    """Create the app-owned dir with its identity file and return it."""
    path = _make_app_dir(project)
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
