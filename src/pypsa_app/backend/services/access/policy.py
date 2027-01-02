"""Project-membership policy, who can do what on a project and why.

Pure, no database session, no FastAPI, and ``project.members`` must already
be loaded. ``services/access/resolve.py`` is the one caller that turns a
refusal into HTTP-shaped errors; every other module treats the returned
``Access`` as final.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import ColumnElement, or_, true

from pypsa_app.backend.errors import ForbiddenError
from pypsa_app.backend.models import Project, ProjectMember, ProjectRole, UserRole

if TYPE_CHECKING:
    from pypsa_app.backend.models import User

ROLE_RANK: dict[ProjectRole, int] = {
    ProjectRole.VIEWER: 1,
    ProjectRole.EDITOR: 2,
    ProjectRole.OWNER: 3,
}


@dataclass(frozen=True)
class Access:
    """The role ``user`` was resolved to hold on ``project``, and how.

    ``via_admin`` is true only when the instance-admin capability granted more
    than the user's membership row, if any.
    """

    user: User
    project: Project
    role: ProjectRole | None
    via_admin: bool = False


def is_admin(user: User) -> bool:
    """Whether ``user`` holds the instance admin role.

    The single bypass that ownership and project-role checks defer to.
    """
    return user.role == UserRole.ADMIN


def membership_role(user: User, project: Project) -> ProjectRole | None:
    """Return the caller's explicit membership row on ``project``, admin bypass aside.

    Reads ``project.members`` in memory rather than querying, so callers
    control how it gets loaded.
    """
    for member in project.members:
        if member.user_id == user.id:
            return member.role
    return None


def effective_role(
    user: User,
    project: Project,
    *,
    instance_visible_enabled: bool,
) -> Access:
    """Return the role that actually governs ``user`` on ``project``.

    Callers hand it an active user (see ``require_active``). An admin is always
    at least owner. For everyone else an explicit membership row wins, and absent
    one, ``instance_visible`` grants a viewer role, but only while
    ``instance_visible_enabled`` (the caller's
    ``settings.auth.sharing_instance_visible_enabled`` read) is true.
    """
    role = membership_role(user, project)
    if is_admin(user) and role != ProjectRole.OWNER:
        return Access(user, project, role=ProjectRole.OWNER, via_admin=True)

    if role is not None:
        return Access(user, project, role=role)

    if instance_visible_enabled and project.instance_visible:
        return Access(user, project, role=ProjectRole.VIEWER)

    return Access(user, project, role=None)


def resolved_role(access: Access) -> ProjectRole:
    """``access.role``, asserting it is set."""
    role = access.role
    if role is None:
        msg = "response built without a resolved role"
        raise AssertionError(msg)
    return role


def satisfies(access: Access, minimum: ProjectRole) -> bool:
    """Return whether ``access`` ranks at or above ``minimum``.

    The ranking is the viewer<editor<owner ladder.
    """
    if access.role is None:
        return False
    return ROLE_RANK[access.role] >= ROLE_RANK[minimum]


def require(access: Access, minimum: ProjectRole) -> None:
    """Raise ``ForbiddenError`` unless ``access`` ranks at or above ``minimum``."""
    if not satisfies(access, minimum):
        msg = f"You need the {minimum.value} role on this project."
        raise ForbiddenError(msg)


def visible_projects_clause(
    user: User, *, instance_visible_enabled: bool
) -> ColumnElement[bool]:
    """Memberships plus instance-visible projects. No admin bypass, ever.

    Deliberately narrower than ``readable_projects_clause``, as admin access stays
    scoped per project through ``require_project`` instead of widening every
    listing. Assumes the caller is already active. The ``instance_visible`` disjunct is
    dropped entirely when ``instance_visible_enabled`` is false.
    """
    membership = Project.members.any(ProjectMember.user_id == user.id)
    if not instance_visible_enabled:
        return membership
    return or_(membership, Project.instance_visible.is_(True))


def readable_projects_clause(
    user: User, *, instance_visible_enabled: bool
) -> ColumnElement[bool]:
    """Return the SQL twin of ``effective_role(...).role is not None``."""
    if is_admin(user):
        return true()
    return visible_projects_clause(
        user, instance_visible_enabled=instance_visible_enabled
    )


__all__ = [
    "ROLE_RANK",
    "Access",
    "effective_role",
    "is_admin",
    "membership_role",
    "readable_projects_clause",
    "require",
    "resolved_role",
    "satisfies",
    "visible_projects_clause",
]
