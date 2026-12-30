"""Project creation, update and the response shapes a route returns."""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Any, NamedTuple, cast

from sqlalchemy import func, select, update
from sqlalchemy.orm import defer

from knowledge import KnowledgeError, Registry
from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.models import (
    AgentSession,
    Document,
    Project,
    ProjectMember,
    ProjectRole,
    Run,
    User,
)
from pypsa_app.backend.schemas.models import ModelListResponse, ModelSummary
from pypsa_app.backend.schemas.project import (
    ProjectContentsResponse,
    ProjectReportRef,
    ProjectResponse,
    ProjectRunRef,
    ProjectUpdate,
)
from pypsa_app.backend.services.access.audit import audit_event
from pypsa_app.backend.services.access.policy import (
    Access,
    require,
    resolved_role,
)
from pypsa_app.backend.services.documents import reports as report_documents
from pypsa_app.backend.services.documents import store
from pypsa_app.backend.services.projects.members import ensure_owner
from pypsa_app.backend.services.projects.template import bind_template
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.folders import folder_identity
from pypsa_app.backend.workdir.git import head_sha_at, origin_url
from pypsa_app.backend.workdir.paths import (
    ensure_app_dir,
    has_git,
    project_dir,
    write_project_identity,
)

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from sqlalchemy import CursorResult
    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.agent import AgentSessionSummary


logger = logging.getLogger(__name__)


def project_contents_response(
    db: Session,
    project: Project,
    user: User,
    summarise: Callable[[Sequence[AgentSession]], list[AgentSessionSummary]],
) -> ProjectContentsResponse:
    """Everything attached to a project, with report network links, newest first.

    `summarise` turns the caller's sessions into their listing rows.

    Sessions are ``user``'s own: assistant chats are private to their creator.
    Other users' chats are only counted, since a delete takes them too.
    """
    runs = db.scalars(
        select(Run)
        .options(defer(Run.snakemake_args, raiseload=True))
        .where(Run.project_id == project.id)
        .order_by(Run.created_at.desc())
    ).all()
    reports = db.scalars(
        select(Document)
        .where(Document.project_id == project.id, Document.kind == "report")
        .order_by(Document.created_at.desc())
    ).all()
    newest = store.current(db, [r.id for r in reports])
    sessions = db.scalars(
        select(AgentSession).where(
            AgentSession.project_id == project.id, AgentSession.user_id == user.id
        )
    ).all()
    other_session_count = db.scalar(
        select(func.count())
        .select_from(AgentSession)
        .where(AgentSession.project_id == project.id, AgentSession.user_id != user.id)
    )
    linked = report_documents.network_paths(
        db, project.id, {r.id: newest[r.id].body["markdown"] for r in reports}
    )
    return ProjectContentsResponse(
        runs=[ProjectRunRef.model_validate(r) for r in runs],
        reports=[
            ProjectReportRef(
                id=r.id,
                name=r.name,
                slug=cast("str", r.slug),
                created_at=r.created_at,
                updated_at=newest[r.id].created_at,
                network_paths=linked[r.id],
            )
            for r in reports
        ],
        sessions=summarise(sessions),
        other_session_count=other_session_count or 0,
    )


_UNTITLED_PROJECT_RE = re.compile(r"^Untitled project (\d+)$")


def _next_untitled_project_name(db: Session, owner: User) -> str:
    """Return the lowest-numbered free "Untitled project N" name for ``owner``.

    Scanned over the names of projects ``owner`` holds a membership row on
    (names need no global uniqueness), so a freed number is reused rather than
    always growing past the current max.
    """
    names = db.scalars(
        select(Project.name)
        .join(ProjectMember, ProjectMember.project_id == Project.id)
        .where(ProjectMember.user_id == owner.id)
        # A coarse SQL prefilter, the regex above stays the exact check.
        .where(Project.name.like("Untitled project %"))
    ).all()
    used = {
        int(match.group(1))
        for name in names
        if (match := _UNTITLED_PROJECT_RE.match(name)) is not None
    }
    n = 1
    while n in used:
        n += 1
    return f"Untitled project {n}"


class WorkflowPin(NamedTuple):
    """A project's workflow origin and commit."""

    url: str | None
    sha: str | None


def current_workflow(project: Project) -> WorkflowPin:
    """Return the project's workflow origin and commit.

    A registered folder is asked each time, as its user moves it on.
    """
    if project.path is None:
        return WorkflowPin(project.workflow_url, project.workflow_sha)
    if not has_git(project):
        return WorkflowPin(None, None)
    root = project_dir(project)
    return WorkflowPin(origin_url(root), head_sha_at(root))


def model_listing(registry: Registry | None = None) -> ModelListResponse:
    """List every model in `registry` (default: the configured one).

    Also return the id a project created without one falls back to.
    """
    entries = (registry or Registry.open(settings.knowledge_path)).models()
    return ModelListResponse(
        default_model=settings.app.default_model,
        models=[ModelSummary.from_entry(entry) for entry in entries],
    )


def model_summary(model_id: str) -> ModelSummary:
    """One model; a `NotFoundError` listing the known ids for an unknown one."""
    registry = Registry.open(settings.knowledge_path)
    try:
        registry.manifest(model_id)
    except KnowledgeError as exc:
        raise NotFoundError(str(exc)) from exc
    entry = next(e for e in registry.models() if e.manifest.id == model_id)
    return ModelSummary.from_entry(entry)


def creation_model(model: str | None, *, given: bool) -> str | None:
    """Return the model id a new project is bound to.

    A request that names none (``given`` false) takes ``app.default_model``, an explicit
    null binds none, and an id the registry does not hold raises
    `UnprocessableError` listing the registry ids.
    """
    if not given:
        return settings.app.default_model
    if model is None:
        return None
    known = Registry.open(settings.knowledge_path).ids()
    if model not in known:
        msg = f"unknown model {model!r}, known models: {', '.join(known) or 'none'}"
        raise UnprocessableError(msg)
    return model


def create_project(
    db: Session,
    owner: User,
    name: str | None,
    *,
    description: str | None = None,
    path: Path | None = None,
    model_id: str | None = None,
    project_id: uuid.UUID | None = None,
) -> Project:
    """Create a project and its owner membership row in one commit.

    ``name=None`` assigns the next free "Untitled project N" and marks
    ``name_is_default`` so a later turn-stream step can rename it; any name
    given leaves the flag clear.

    ``model_id`` is the registry model the project is bound to, null for none.

    ``path`` registers an existing folder, which is stamped with the project
    identity, ``project_id`` if one is given. A
    provisioned project (no ``path``) gets its app-owned `.pypsa-app/` container
    the moment the row exists, before the workflow is filled, so the assistant's
    session artifacts work with no source.
    """
    name_is_default = name is None
    resolved_name = name if name is not None else _next_untitled_project_name(db, owner)
    project = Project(
        id=project_id,
        name=resolved_name,
        description=description,
        name_is_default=name_is_default,
        path=str(path) if path is not None else None,
        folder_identity=folder_identity(path) if path is not None else None,
        model_id=model_id,
    )
    ensure_owner(project, owner.id)
    if path is None and model_id is not None and settings.store_bucket_enabled:
        bind_template(db, project)
    db.add(project)
    db.commit()
    db.refresh(project)
    if path is None:
        ensure_app_dir(project)
    else:
        write_project_identity(project)
    return project


def add_fork_project(db: Session, source: Project, owner: User) -> Project:
    """Return a provisioned copy of ``source``'s own fields owned by ``owner``, flushed.

    The working directory and the copied rows are the fork service's to add. The copy
    of a registered folder is pinned at its `HEAD`, so the user's commits are part of
    the workflow there too.
    """
    workflow = current_workflow(source)
    project = Project(
        name=f"{source.name[:248]} (fork)",
        name_is_default=False,
        description=source.description,
        model_id=source.model_id,
        workflow_url=workflow.url,
        workflow_ref=source.workflow_ref,
        workflow_sha=workflow.sha,
        workflow_error=source.workflow_error,
        template_id=source.template_id,
        source_state=source.source_state,
        forked_from_id=source.id,
        path=None,
        instance_visible=False,
    )
    ensure_owner(project, owner.id)
    db.add(project)
    db.flush()
    return project


def add_template_holder(db: Session, model_id: str, commit: str) -> Project:
    """Return the memberless project that holds a model's template, flushed."""
    project = Project(
        name=f"template:{model_id}@{commit[:12]}",
        model_id=model_id,
        instance_visible=False,
        path=None,
    )
    db.add(project)
    db.flush()
    return project


def update_project(db: Session, access: Access, body: ProjectUpdate) -> Project:
    """Apply a project's editable fields, auditing a visibility flip.

    Presence, not value, decides whether description is touched: an explicit
    null clears it, an absent field leaves what is there, which is why it
    reads ``model_fields_set`` rather than testing for None. Turning
    instance-wide visibility on refuses outright while the instance itself
    has sharing disabled; turning it off never does, and the audit event
    fires only when the flag actually flips, not on a same-value resend.
    """
    require(access, ProjectRole.OWNER)
    project = access.project
    if body.name is not None:
        project.name = body.name
        project.name_is_default = False

    sent = body.model_fields_set
    if "description" in sent:
        project.description = body.description

    visibility_changed = False
    if body.instance_visible is not None:
        if body.instance_visible and not settings.auth.sharing_instance_visible_enabled:
            msg = "Instance-wide visibility is disabled on this instance"
            raise UnprocessableError(msg)
        visibility_changed = body.instance_visible != project.instance_visible
        project.instance_visible = body.instance_visible

    db.commit()
    db.refresh(project)

    if visibility_changed:
        audit_event(
            "project.visibility_changed",
            actor=access.user,
            project=project,
            instance_visible=str(project.instance_visible),
        )

    return project


_MAX_PROJECT_NAME_LENGTH = 255


def _clean_generated_project_name(name: str) -> str:
    """Collapse whitespace and truncate to the column's max length."""
    cleaned = " ".join(name.split())
    return cleaned[:_MAX_PROJECT_NAME_LENGTH].rstrip()


def apply_generated_project_name(
    db: Session, project_id: uuid.UUID, name: str, *, commit: bool = True
) -> str | None:
    """Write an auto-generated project name, guarded on ``name_is_default``.

    The guard sits inside the UPDATE itself so a user rename (or the
    registered-directory name it started with) landing at any point before the
    write wins.

    Returns ``None`` without writing when the project is gone, the flag is
    already clear, or the cleaned name is empty (the flag stays set in that
    last case, so a later attempt may still land). Never audited: project
    renames aren't audited today (see ``update_project``), and this keeps it
    that way. With ``commit=False`` the caller owns the transaction.
    """
    project = db.get(Project, project_id)
    if project is None or not project.name_is_default:
        return None
    new_name = _clean_generated_project_name(name)
    if not new_name:
        return None
    # Setting updated_at to its own column value suppresses `onupdate`, and
    # the flag in the WHERE makes rename-wins hold atomically.
    result = cast(
        "CursorResult[Any]",
        db.execute(
            update(Project)
            .where(Project.id == project_id, Project.name_is_default.is_(True))
            .values(name=new_name, name_is_default=False, updated_at=Project.updated_at)
        ),
    )
    if commit:
        db.commit()
    if result.rowcount == 0:
        return None
    return new_name


def project_response(project: Project, access: Access) -> ProjectResponse:
    """Return a project's response, stamped with the access it was resolved under."""
    role = resolved_role(access)
    instance_visible_enabled = settings.auth.sharing_instance_visible_enabled
    return ProjectResponse(
        id=project.id,
        name=project.name,
        description=project.description,
        path=project.path,
        path_missing=project.path is not None and not project_dir(project).is_dir(),
        model_id=project.model_id,
        instance_visible=instance_visible_enabled and project.instance_visible,
        name_is_default=project.name_is_default,
        effective_role=role,
        via_admin=access.via_admin,
        created_at=project.created_at,
        updated_at=project.updated_at,
    )


def owner_project_response(project: Project, owner: User) -> ProjectResponse:
    """Return a freshly created project's response, its creator being the owner."""
    return project_response(project, Access(owner, project, role=ProjectRole.OWNER))
