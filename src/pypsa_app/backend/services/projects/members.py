"""Project-membership service: add, promote/demote, remove and look up members.

Ownership lives only in ``project_members`` rows (no per-project creator
column), so the only invariant here, no owner-less project, is enforced by
counting membership rows rather than reading a stored "owner" field off the
project itself.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import and_, select
from sqlalchemy.orm import joinedload

from pypsa_app.backend.errors import ConflictError, NotFoundError
from pypsa_app.backend.models import (
    Project,
    ProjectMember,
    ProjectRole,
    User,
    UserStatus,
    email_matches,
    username_matches,
)
from pypsa_app.backend.schemas.project import (
    FindMemberResponse,
    FoundMember,
    ProjectMemberListResponse,
    ProjectMemberResponse,
)
from pypsa_app.backend.services.access.audit import audit_event
from pypsa_app.backend.services.access.policy import ROLE_RANK, require

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.access.policy import Access


def _get_member(db: Session, project: Project, user_id: UUID) -> ProjectMember | None:
    """Return the membership row for ``user_id`` on ``project``, or None."""
    # The access check loaded this row before the owner lock, so its role may be stale.
    return db.get(ProjectMember, (project.id, user_id), populate_existing=True)


def _lock_owners(db: Session, project: Project) -> int:
    """Lock the OWNER rows of ``project`` until commit and return how many there are."""
    # An owner promoted while this waits for the lock is not counted, so the result can
    # be too low, even 0, but never too high.
    # Postgres refuses FOR UPDATE with an aggregate.
    owner_ids = db.scalars(
        select(ProjectMember.user_id)
        .where(
            ProjectMember.project_id == project.id,
            ProjectMember.role == ProjectRole.OWNER,
        )
        .order_by(ProjectMember.user_id)
        .with_for_update()
    ).all()
    return len(owner_ids)


def ensure_owner(project: Project, user_id: UUID) -> None:
    """Add ``user_id`` as owner unless already one, the caller commits."""
    if any(member.user_id == user_id for member in project.members):
        return
    project.members.append(ProjectMember(user_id=user_id, role=ProjectRole.OWNER))


def list_members(db: Session, project: Project) -> ProjectMemberListResponse:
    """Every membership row on ``project``, owners first, then by join order."""
    members = db.scalars(
        select(ProjectMember)
        .options(joinedload(ProjectMember.user))
        .where(ProjectMember.project_id == project.id)
    ).all()
    ordered = sorted(members, key=lambda m: (-ROLE_RANK[m.role], m.created_at))
    return ProjectMemberListResponse(
        data=[ProjectMemberResponse.model_validate(m) for m in ordered]
    )


def add_member(
    db: Session, access: Access, *, user_id: UUID, role: ProjectRole
) -> ProjectMemberResponse:
    """Add a user to a project at ``role``.

    A pending or disabled user can still be added, membership is independent
    of whether they can currently sign in; that gates at request time, not
    here.
    """
    require(access, ProjectRole.OWNER)
    project = access.project
    user = db.get(User, user_id)
    if user is None:
        msg = "User not found"
        raise NotFoundError(msg)
    if _get_member(db, project, user_id) is not None:
        msg = "User is already a member"
        raise ConflictError(msg)

    member = ProjectMember(project_id=project.id, user_id=user_id, role=role)
    db.add(member)
    db.commit()
    db.refresh(member)

    audit_event(
        "member.added",
        actor=access.user,
        project=project,
        subject_id=str(user_id),
        role=role.value,
    )
    return ProjectMemberResponse.model_validate(member)


def change_role(
    db: Session, access: Access, *, user_id: UUID, role: ProjectRole
) -> ProjectMemberResponse:
    """Change an existing member's role.

    Refuses to demote a project's only owner. An owner may change their own
    role, subject to the same last-owner rule.
    """
    require(access, ProjectRole.OWNER)
    project = access.project
    owners = _lock_owners(db, project)
    member = _get_member(db, project, user_id)
    if member is None:
        msg = "Not a member"
        raise NotFoundError(msg)

    old_role = member.role
    if old_role == ProjectRole.OWNER and role != ProjectRole.OWNER and owners <= 1:
        msg = "A project needs at least one owner"
        raise ConflictError(msg)

    member.role = role
    db.commit()
    db.refresh(member)

    audit_event(
        "member.role_changed",
        actor=access.user,
        project=project,
        subject_id=str(user_id),
        role=role.value,
        old_role=old_role.value,
    )
    return ProjectMemberResponse.model_validate(member)


def remove_member(db: Session, access: Access, *, user_id: UUID) -> None:
    """Remove a member.

    An owner may remove themselves, subject to the same last-owner rule as
    everyone else.
    """
    require(access, ProjectRole.OWNER)
    project = access.project
    owners = _lock_owners(db, project)
    member = _get_member(db, project, user_id)
    if member is None:
        msg = "Not a member"
        raise NotFoundError(msg)
    if member.role == ProjectRole.OWNER and owners <= 1:
        msg = "A project needs at least one owner"
        raise ConflictError(msg)

    role = member.role
    db.delete(member)
    db.commit()

    audit_event(
        "member.removed",
        actor=access.user,
        project=project,
        subject_id=str(user_id),
        role=role.value,
    )


def lookup_user(db: Session, access: Access, q: str) -> FindMemberResponse:
    """Find the one active user whose full name or confirmed address is `q`."""
    require(access, ProjectRole.OWNER)
    q = q.strip()
    if not q:
        return FindMemberResponse(user=None)

    # A name that looks like an address must not be offered in its owner's place.
    by_address = "@" in q
    # An unconfirmed address may be someone else's, so it finds nobody.
    match = (
        and_(User.email_confirmed, email_matches(q))
        if by_address
        else username_matches(q)
    )
    user = db.scalars(
        select(User).where(User.status == UserStatus.ACTIVE, match)
    ).first()
    if user is None:
        return FindMemberResponse(user=None)

    return FindMemberResponse(
        user=FoundMember(
            id=user.id,
            username=user.username,
            avatar_url=user.avatar_url,
            email=user.email if by_address else None,
        )
    )


__all__ = [
    "add_member",
    "change_role",
    "list_members",
    "lookup_user",
    "remove_member",
]
