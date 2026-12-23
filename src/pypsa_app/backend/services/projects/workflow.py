"""A project's workflow status, derived from its template fill and its workdir.

The project row only caches what was observed from the checkout (`workflow_url` from
`origin`, `workflow_sha` from `HEAD`). A template-bound project reports its fill, any
other project reports whether its workflow is on disk.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from starlette.concurrency import run_in_threadpool

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.project import WorkflowStatusResponse
from pypsa_app.backend.services.projects.template import is_unfilled
from pypsa_app.backend.workdir import git as workdir_git
from pypsa_app.backend.workdir import paths as workdir_paths
from pypsa_app.backend.workdir.paths import not_ready_error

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
    fill failed, and `ready` once filled. Any other project is `ready` when its workflow
    is on disk, else `absent`.
    """
    if project.source_state is not None:
        return _template_state(project)
    if workdir_paths.has_workflow(project):
        return "ready", None
    return "absent", not_ready_error(project).detail


async def workflow_status(project: Project) -> WorkflowStatusResponse:
    """Return the project's workflow status.

    That is `workflow_state` plus the branch when ready.
    """
    state, error = await run_in_threadpool(workflow_state, project)
    branch = None
    if state == "ready":
        # An unborn HEAD (a registered project's bare `git init` dir) or a
        # checkout damaged on disk after the row was written both raise
        # here; either way there's no branch to report.
        try:
            branch = await run_in_threadpool(workdir_git.current_branch, project)
        except UnprocessableError:
            branch = None
    return WorkflowStatusResponse(
        status=state,
        error=error,
        workflow_url=project.workflow_url,
        workflow_sha=project.workflow_sha if state == "ready" else None,
        branch=branch,
    )
