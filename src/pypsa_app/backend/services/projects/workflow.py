"""A project's workflow status, derived from its template fill and its workdir.

A template-bound project reports its fill, any other project reports whether its
workflow is on disk. Origin and commit come from `current_workflow`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from starlette.concurrency import run_in_threadpool

from pypsa_app.backend.errors import UnavailableError, UnprocessableError
from pypsa_app.backend.schemas.project import WorkflowStatusResponse
from pypsa_app.backend.services.projects.history import refuse_half_rebuilt
from pypsa_app.backend.services.projects.project import current_workflow
from pypsa_app.backend.services.projects.template import is_unfilled
from pypsa_app.backend.workdir import git as workdir_git
from pypsa_app.backend.workdir import history
from pypsa_app.backend.workdir import paths as workdir_paths
from pypsa_app.backend.workdir.paths import is_cold, not_ready_error

if TYPE_CHECKING:
    from pypsa_app.backend.models import Project


WorkflowState = Literal["absent", "unfilled", "ready", "failed"]


def _template_state(project: Project) -> tuple[WorkflowState, str | None]:
    if not is_unfilled(project):
        return "ready", None
    if project.workflow_error is not None:
        return "failed", project.workflow_error
    return "unfilled", None


def workflow_state(project: Project) -> tuple[WorkflowState, str | None]:
    """Return the project's workflow state and error.

    A template-bound project is `unfilled` until filled, `failed` with the error when a
    fill failed, and `ready` once filled. Any other project is `ready` when it has
    git, else `absent`. No Snakefile is asked for, since a run can name any.
    """
    if project.source_state is not None:
        return _template_state(project)
    problem = workdir_paths.git_problem(project)
    if problem is None:
        return "ready", None
    if workdir_paths.folder_present(project):
        return "absent", problem
    return "absent", not_ready_error(project).detail


def _history_branch(project: Project) -> tuple[str | None, str | None]:
    """Return the history's branch, and why there is none to download for now."""
    try:
        refuse_half_rebuilt(project)
    except UnavailableError as exc:
        return None, exc.detail
    if is_cold(project):
        return None, not_ready_error(project).detail
    if history.tip(project) is None:
        return None, None
    return history.branch_name(project), None


async def workflow_status(project: Project) -> WorkflowStatusResponse:
    """Return the project's workflow status.

    That is `workflow_state` plus the checkout's branch and the history's when ready.
    """
    state, error = await run_in_threadpool(workflow_state, project)
    branch = history_branch = None
    if state == "ready":
        history_branch, error = await run_in_threadpool(_history_branch, project)
        # An unborn HEAD (a registered project's bare `git init` dir) or a
        # checkout damaged on disk after the row was written both raise
        # here; either way there's no branch to report.
        try:
            branch = await run_in_threadpool(workdir_git.current_branch, project)
        except UnprocessableError:
            branch = None
    workflow = await run_in_threadpool(current_workflow, project)
    return WorkflowStatusResponse(
        status=state,
        error=error,
        workflow_url=workflow.url,
        workflow_sha=workflow.sha if state == "ready" else None,
        branch=branch,
        history_branch=history_branch,
    )
