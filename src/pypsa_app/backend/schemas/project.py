"""Project request and response schemas."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from pypsa_app.backend.models import ProjectRole, RunStatus
from pypsa_app.backend.schemas.agent import AgentSessionSummary
from pypsa_app.backend.schemas.auth import UserPublicResponse
from pypsa_app.backend.schemas.common import ListMeta, name_not_blank
from pypsa_app.backend.schemas.limits import Name, Note

# A directory on the local disk, an absolute path can exceed ``PATH_MAX``.
LOCAL_PATH_MAX = 4_096


class ProjectResponse(BaseModel):
    """Project API response.

    A project can have multiple owners under membership roles, so there is
    no ``user_id`` field. Ownership is expressed per caller as
    ``effective_role`` and ``via_admin``.
    """

    id: UUID
    name: str
    description: str | None = None
    # Set for a registered project, the user's own directory and its workdir.
    # Null for a provisioned one, whose workdir the app owns.
    path: str | None = None
    # Whether that directory is currently gone. Derived rather than stored, so
    # it answers for the tree as it is now.
    path_missing: bool = False
    # The registry model the project is bound to, null for a general-only one.
    model_id: str | None = None
    # Whether a viewer role is open to every active user with no membership row.
    instance_visible: bool = False
    # Whether ``name`` is still the app-assigned placeholder.
    name_is_default: bool = False
    # The caller's own role on this project, and whether it came from the
    # admin capability rather than an explicit membership row.
    effective_role: ProjectRole
    via_admin: bool = False
    created_at: datetime
    updated_at: datetime


class ProjectCreate(BaseModel):
    """``name`` absent (or ``None``) assigns the next free "Untitled project N".

    ``model`` is a registry model id. Absent binds ``default_model``, an explicit
    null binds none (a general-only project).
    """

    name: Name | None = Field(default=None, min_length=1)
    description: Note | None = None
    model: Name | None = None

    _name_not_blank = field_validator("name")(name_not_blank)


class ProjectUpdate(BaseModel):
    """Fields a project owner can update. Absent means untouched.

    An explicit null clears the description, which is why the route reads
    model_fields_set rather than testing for None.
    """

    name: Name | None = Field(default=None, min_length=1)
    description: Note | None = None
    instance_visible: bool | None = None

    _name_not_blank = field_validator("name")(name_not_blank)


class ProjectRunRef(BaseModel):
    id: UUID
    workflow: str
    configfile: str | None = None
    status: RunStatus
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ProjectReportRef(BaseModel):
    id: UUID
    name: str
    slug: str
    created_at: datetime
    updated_at: datetime
    network_paths: list[str]


class ProjectContentsResponse(BaseModel):
    """Everything a project holds, the blast radius a delete would take."""

    runs: list[ProjectRunRef]
    reports: list[ProjectReportRef]
    sessions: list[AgentSessionSummary]
    # Other members' chats are private yet go with the project, so only counted.
    other_session_count: int


class WorkdirEntryResponse(BaseModel):
    """One child of a listed workdir directory, keyed by its relative path."""

    name: str
    path: str
    kind: Literal["dir", "file"]
    size: int | None = None


class WorkflowStatusResponse(BaseModel):
    """A project's workflow status.

    `failed` carries the last fill's error, `ready` one only while the checkout is
    not on disk or only half rebuilt. `branch` is null before `ready`.
    `history_branch` is the branch a history download carries, null without a commit
    and while `ready` has an error.
    """

    status: Literal["absent", "unfilled", "ready", "failed"]
    error: str | None = None
    workflow_url: str | None = None
    workflow_sha: str | None = None
    branch: str | None = None
    history_branch: str | None = None


class ProjectOpenFileRequest(BaseModel):
    """Open the network file at ``path`` as a new project.

    Synchronous, the file must be an existing `.nc`.
    """

    path: str = Field(min_length=1, max_length=LOCAL_PATH_MAX)


class ProjectRegisterRequest(BaseModel):
    """Adopt the directory at ``path`` as a project.

    Synchronous, the directory must already exist.
    """

    path: str = Field(min_length=1, max_length=LOCAL_PATH_MAX)


class DirectoryEntry(BaseModel):
    """One child of a browsed directory, as the directory picker shows it."""

    name: str
    path: str
    kind: Literal["dir", "file"]
    is_git_repo: bool = False


class DirectoryListingResponse(BaseModel):
    """The immediate children of one directory, plus the way back up."""

    path: str
    parent: str | None = None
    entries: list[DirectoryEntry]


class ProjectListMeta(ListMeta):
    """Pagination meta for the project list."""


class ProjectListResponse(BaseModel):
    data: list[ProjectResponse]
    meta: ProjectListMeta


class ProjectMemberResponse(BaseModel):
    """One user's role on a project, as the membership list shows it."""

    user: UserPublicResponse
    role: ProjectRole
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ProjectMemberAdd(BaseModel):
    """Add an existing, already-known user to a project by id."""

    user_id: UUID
    role: ProjectRole = ProjectRole.VIEWER


class ProjectMemberRoleUpdate(BaseModel):
    """Change one member's role."""

    role: ProjectRole


class ProjectMemberListResponse(BaseModel):
    data: list[ProjectMemberResponse]


class FoundMember(UserPublicResponse):
    """A looked-up user, with the address only when it was the address typed."""

    email: str | None = None


class FindMemberResponse(BaseModel):
    """The user an owner can add, null when nobody matches."""

    user: FoundMember | None


class AdminProjectResponse(BaseModel):
    """A project row as the admin project list reports it.

    Unlike ``ProjectResponse``, ``instance_visible`` is the raw stored value,
    never masked by whether instance-wide visibility is currently enabled —
    an admin auditing projects needs to see what is actually on the row.
    Ownership and content are reported as counts plus the owner list, not the
    caller's own role, since this list has no "caller's role" to speak of.
    """

    id: UUID
    name: str
    instance_visible: bool
    owners: list[UserPublicResponse]
    member_count: int
    run_count: int
    report_count: int
    session_count: int
    created_at: datetime
    updated_at: datetime


class AdminProjectListResponse(BaseModel):
    data: list[AdminProjectResponse]
    meta: ListMeta
