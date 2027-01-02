"""Workflow edits a study finds already in the checkout: listed once, revertible."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from starlette.concurrency import run_in_threadpool

from pypsa_app.backend.database import begin_write, new_session
from pypsa_app.backend.errors import ConflictError, UnprocessableError
from pypsa_app.backend.models import Project, ProjectRole
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.projects.history import (
    commit_pending_locked,
    refuse_half_rebuilt,
    user_identity,
)
from pypsa_app.backend.services.projects.locks import history_lock
from pypsa_app.backend.services.projects.project import current_workflow
from pypsa_app.backend.services.projects.publish import request_publish
from pypsa_app.backend.services.runs.dispatch import ensure_workdir
from pypsa_app.backend.services.runs.live import (
    hold_off_runs,
    require_workdir_writable,
)
from pypsa_app.backend.services.study.checks.workflow_code import is_workflow_code
from pypsa_app.backend.services.study.lifecycle import open_study_of
from pypsa_app.backend.workdir import git, history
from pypsa_app.backend.workdir.paths import require_git

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession
    from pypsa_app.backend.services.access.policy import Access
    from pypsa_app.backend.workdir.git import Restored

logger = logging.getLogger(__name__)


def workflow_baseline(project: Project) -> str | None:
    """Return the commit holding the project's original workflow, None without one.

    An app-owned project commits its edits, so only the pin shows them. In a
    registered folder the user's own commits are the workflow.
    """
    return current_workflow(project).sha


def workflow_edits(project: Project, baseline: str | None = None) -> list[str]:
    """Return the workflow files that differ from the baseline, sorted.

    Changed and deleted files of the baseline, plus new code. Other new files are
    outputs or configs. A file that only a content filter of the checkout changed
    is none. `baseline` defaults to `workflow_baseline`, and without one the list is
    empty.
    """
    if baseline is None:
        baseline = workflow_baseline(project)
    if baseline is None:
        return []
    tree = git.snapshot_tree(project, history.tip(project) or baseline)
    original = git.tree_paths(project, baseline)
    return sorted(
        path
        for path in git.edited_paths(project, baseline, tree)
        if path in original or is_workflow_code(path)
    )


def _locked_edits(project_id: uuid.UUID) -> list[str] | None:
    with history_lock(project_id):
        with new_session() as db:
            project = db.get_one(Project, project_id)
        refuse_half_rebuilt(project)
        if workflow_baseline(project) is None:
            return None
        return workflow_edits(project)


async def record_leftovers(db: Session, access: Access, session: AgentSession) -> None:
    """Write the open study's leftover edits, on the first call for it only.

    Commits the open transaction. A list that cannot be made stays null and is
    logged, so the caller's work goes on.
    """
    require(access, ProjectRole.EDITOR)
    study = open_study_of(db, session.id)
    if study is None or study.leftovers_checked:
        return
    study.leftovers_checked = True
    project, study_id = access.project, study.id
    # Both the restore of a cold workdir and the history lock need it closed.
    db.commit()
    try:
        # A cold workdir would read as every file deleted. No later call retries, so
        # the wait for its lock has no limit.
        await ensure_workdir(db, project, wait=None)
        db.commit()
        edits = await run_in_threadpool(_locked_edits, project.id)
        if edits is None:
            logger.warning(
                "No workflow baseline to list leftover edits against",
                extra={"study_id": str(study_id)},
            )
            return
        study.leftover_edits = edits
        db.commit()
    except Exception:
        db.rollback()
        logger.warning(
            "Listing leftover edits failed",
            exc_info=True,
            extra={"study_id": str(study_id)},
        )


def revert_leftovers(
    db: Session,
    access: Access,
    session: AgentSession,
    paths: list[str],
    *,
    turn_id: uuid.UUID,
) -> Restored:
    """Put recorded leftover `paths` back to the baseline, new files removed.

    No paths means the user keeps what is left, so the list is emptied. The commit
    belongs to the reply `turn_id`, so its card lists the files and Undo restores
    them.

    The current state is committed to the app's history first, so it can be
    recovered. A Git LFS file is kept as it is. No ref of a registered checkout moves
    besides the app's own. Refuses a path the study did not record, and a live run.
    """
    require(access, ProjectRole.EDITOR)
    project = access.project
    study = open_study_of(db, session.id)
    recorded = set(study.leftover_edits or []) if study else set()
    if unlisted := sorted(set(paths) - recorded):
        msg = f"Not a recorded leftover edit: {', '.join(unlisted)}"
        raise UnprocessableError(msg)
    if study is None:
        msg = "This session has no open study"
        raise ConflictError(msg)
    if not paths:
        # A list that was never made stays null, which reads as unchecked.
        if study.leftover_edits is not None:
            study.leftover_edits = []
            db.commit()
        return git.Restored(0, [])
    require_workdir_writable(db, project)
    # The history lock comes ahead of any row lock, so end the transaction first.
    db.commit()
    with history_lock(project.id):
        refuse_half_rebuilt(project)
        require_git(project)
        commit_pending_locked(project.id, user_id=access.user.id)
        baseline = workflow_baseline(project)
        if baseline is None:
            msg = "The project's original workflow version is unknown"
            raise ConflictError(msg)
        # Ahead of the restore, so no materialise resets the files under it.
        request_publish(db, project.id, cause="write")
        db.commit()
        # SQLite has no row locks, its write lock is what holds off a new run.
        begin_write(db)
        hold_off_runs(db, project)
        current = git.snapshot_tree(project, history.tip(project) or baseline)
        # The baseline holds only the pointer of an LFS file, not what to put back.
        lfs = git.lfs_paths(project, baseline, set(paths))
        wanted = sorted(set(paths) - lfs)
        target = git.graft_paths(project, current, baseline, wanted)
        restored = git.restore_paths(project, target, current)
        restored = restored._replace(kept=sorted(lfs.union(restored.kept)))
        put_back = set(paths) - set(restored.kept)
        history.commit_paths(
            project,
            put_back,
            author=user_identity(access.user),
            subject="Revert leftover workflow edits",
            trailers=[("Turn", str(turn_id))],
            # Not read back from disk, where an ignore rule hides a restored file.
            tree=target,
        )
        db.refresh(study, with_for_update=True)
        study.leftover_edits = [
            p for p in study.leftover_edits or [] if p not in put_back
        ]
        db.commit()
    return restored


def relist_leftovers(
    db: Session, access: Access, session: AgentSession, paths: set[str]
) -> None:
    """Record `paths` as leftover again, their revert being undone. Does not commit."""
    require(access, ProjectRole.EDITOR)
    study = open_study_of(db, session.id)
    if study is None or not paths:
        return
    db.refresh(study, with_for_update=True)
    study.leftover_edits = sorted(paths.union(study.leftover_edits or []))
