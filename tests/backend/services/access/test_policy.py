"""Tests for policy.py, the project-membership matrix every project route relies on.

Most cases build in-memory Project/User objects since effective_role, satisfies
and membership_role never touch the database. Only visible_projects_clause is a
SQL query and needs the db fixture.
"""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import ForbiddenError, UnauthenticatedError
from pypsa_app.backend.models import (
    Project,
    ProjectMember,
    ProjectRole,
    User,
    UserRole,
    UserStatus,
)
from pypsa_app.backend.services.access.policy import (
    ROLE_RANK,
    Access,
    effective_role,
    is_admin,
    membership_role,
    readable_projects_clause,
    require,
    resolved_role,
    satisfies,
    visible_projects_clause,
)
from pypsa_app.backend.services.accounts.auth import (
    AccountDisabledError,
    AccountPendingError,
    require_active,
)
from tests.support.users import add_member, add_project, add_user


def user(
    role: UserRole = UserRole.MEMBER, status: UserStatus = UserStatus.ACTIVE
) -> User:
    u = User(username=f"u-{uuid.uuid4().hex[:8]}", role=role, status=status)
    u.id = uuid.uuid4()
    return u


def project(*, instance_visible: bool = False) -> Project:
    p = Project(name="p", instance_visible=instance_visible)
    p.id = uuid.uuid4()
    return p


def _access(role: ProjectRole | None) -> Access:
    return Access(user(), project(), role=role)


def _held(access: Access) -> tuple[ProjectRole | None, bool]:
    return access.role, access.via_admin


def membered(p: Project, u: User, role: ProjectRole) -> Project:
    p.members.append(ProjectMember(project_id=p.id, user_id=u.id, role=role))
    return p


# --- effective_role: the matrix -------------------------------------------


@pytest.mark.parametrize(
    ("member_role", "instance_visible", "user_role", "status", "expected"),
    [
        # no membership row at all
        (
            None,
            False,
            UserRole.MEMBER,
            UserStatus.ACTIVE,
            (None, False),
        ),
        (
            None,
            True,
            UserRole.MEMBER,
            UserStatus.ACTIVE,
            (ProjectRole.VIEWER, False),
        ),
        (
            None,
            False,
            UserRole.ADMIN,
            UserStatus.ACTIVE,
            (ProjectRole.OWNER, True),
        ),
        (
            None,
            True,
            UserRole.ADMIN,
            UserStatus.ACTIVE,
            (ProjectRole.OWNER, True),
        ),
        # for a plain member an explicit membership row wins, at every rank
        (
            ProjectRole.VIEWER,
            False,
            UserRole.MEMBER,
            UserStatus.ACTIVE,
            (ProjectRole.VIEWER, False),
        ),
        (
            ProjectRole.EDITOR,
            False,
            UserRole.MEMBER,
            UserStatus.ACTIVE,
            (ProjectRole.EDITOR, False),
        ),
        (
            ProjectRole.OWNER,
            False,
            UserRole.MEMBER,
            UserStatus.ACTIVE,
            (ProjectRole.OWNER, False),
        ),
        (
            ProjectRole.VIEWER,
            False,
            UserRole.ADMIN,
            UserStatus.ACTIVE,
            (ProjectRole.OWNER, True),
        ),
        (
            ProjectRole.EDITOR,
            False,
            UserRole.ADMIN,
            UserStatus.ACTIVE,
            (ProjectRole.OWNER, True),
        ),
        # an admin's owner row is no override
        (
            ProjectRole.OWNER,
            False,
            UserRole.ADMIN,
            UserStatus.ACTIVE,
            (ProjectRole.OWNER, False),
        ),
        (
            ProjectRole.OWNER,
            True,
            UserRole.MEMBER,
            UserStatus.ACTIVE,
            (ProjectRole.OWNER, False),
        ),
        # status is `require_active`'s business, not the ladder's
        (
            ProjectRole.OWNER,
            False,
            UserRole.MEMBER,
            UserStatus.DISABLED,
            (ProjectRole.OWNER, False),
        ),
    ],
)
def test_effective_role_matrix(
    member_role: ProjectRole | None,
    *,
    instance_visible: bool,
    user_role: UserRole,
    status: UserStatus,
    expected: tuple[ProjectRole | None, bool],
) -> None:
    u = user(role=user_role, status=status)
    p = project(instance_visible=instance_visible)
    if member_role is not None:
        membered(p, u, member_role)

    access = effective_role(u, p, instance_visible_enabled=True)

    assert _held(access) == expected
    assert (access.user, access.project) == (u, p)


# --- effective_role: the instance_visible_enabled flag itself -------------


def test_instance_visible_flag_on_plus_setting_disabled_gives_no_access() -> None:
    u = user()
    p = project(instance_visible=True)

    assert _held(effective_role(u, p, instance_visible_enabled=False)) == (None, False)


def test_membership_still_wins_when_instance_visible_enabled_is_false() -> None:
    u = user()
    p = membered(project(instance_visible=True), u, ProjectRole.EDITOR)

    assert _held(effective_role(u, p, instance_visible_enabled=False)) == (
        ProjectRole.EDITOR,
        False,
    )


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (UserStatus.PENDING, AccountPendingError),
        (UserStatus.DISABLED, AccountDisabledError),
    ],
)
def test_active_gate_refuses_a_non_active_user_the_ladder_does_not(
    status: UserStatus, error: type[ForbiddenError]
) -> None:
    u = user(UserRole.ADMIN, status)

    with pytest.raises(error):
        require_active(u)
    assert effective_role(u, project(), instance_visible_enabled=True).via_admin


def test_active_gate_refuses_no_identity_and_returns_an_active_user() -> None:
    with pytest.raises(UnauthenticatedError) as exc:
        require_active(None)
    assert exc.value.detail == "Authentication required"
    u = user()
    assert require_active(u) is u


# --- membership_role: the row alone, no admin or visibility bypass --------


def test_membership_role_ignores_admin_and_instance_visible() -> None:
    admin = user(UserRole.ADMIN)
    p = project(instance_visible=True)

    assert membership_role(admin, p) is None


def test_membership_role_returns_the_explicit_row() -> None:
    member = user()
    p = membered(project(), member, ProjectRole.EDITOR)

    assert membership_role(member, p) == ProjectRole.EDITOR


# --- satisfies: viewer < editor < owner -----------------------------------


def test_satisfies_orders_the_ladder() -> None:
    assert (
        ROLE_RANK[ProjectRole.VIEWER]
        < ROLE_RANK[ProjectRole.EDITOR]
        < ROLE_RANK[ProjectRole.OWNER]
    )

    assert satisfies(_access(ProjectRole.OWNER), ProjectRole.VIEWER)
    assert satisfies(_access(ProjectRole.OWNER), ProjectRole.EDITOR)
    assert satisfies(_access(ProjectRole.OWNER), ProjectRole.OWNER)
    assert satisfies(_access(ProjectRole.EDITOR), ProjectRole.VIEWER)
    assert not satisfies(_access(ProjectRole.EDITOR), ProjectRole.OWNER)
    assert not satisfies(_access(ProjectRole.VIEWER), ProjectRole.EDITOR)
    assert not satisfies(_access(None), ProjectRole.VIEWER)


# --- visible_projects_clause: the SQL twin --------------------------------


def test_visible_projects_clause_agrees_with_effective_role_row_by_row_for_non_admins(
    db: Session,
) -> None:
    """For non-admins, the clause and effective_role agree on every row, since a
    role exists only when the clause includes it. Admins are the deliberate
    exception, covered separately below."""
    owner = add_user(db)
    viewer = add_user(db)
    stranger = add_user(db)

    mine = add_project(db, owner, name="mine")
    add_member(db, mine, viewer, ProjectRole.VIEWER)
    visible_to_all = add_project(db, owner, instance_visible=True, name="open")
    private_to_others = add_project(db, owner, name="private")

    for caller in (owner, viewer, stranger):
        visible_ids = set(
            db.scalars(
                select(Project.id).where(
                    visible_projects_clause(caller, instance_visible_enabled=True)
                )
            ).all()
        )
        for candidate in (mine, visible_to_all, private_to_others):
            db.refresh(candidate)
            expected = (
                effective_role(caller, candidate, instance_visible_enabled=True).role
                is not None
            )
            assert (candidate.id in visible_ids) is expected, (
                caller.username,
                candidate.name,
            )


def test_visible_projects_clause_admin_still_sees_memberships_and_instance_visible(
    db: Session,
) -> None:
    owner = add_user(db)
    admin = add_user(db, role=UserRole.ADMIN)
    add_project(db, owner, name="not-a-member-and-hidden")
    visible = add_project(db, owner, instance_visible=True, name="open-to-all")
    mine = add_project(db, admin, name="mine")

    visible_ids = set(
        db.scalars(
            select(Project.id).where(
                visible_projects_clause(admin, instance_visible_enabled=True)
            )
        ).all()
    )

    assert visible_ids == {visible.id, mine.id}


@pytest.mark.parametrize("instance_visible_enabled", [True, False], ids=["on", "off"])
def test_readable_projects_clause_agrees_with_effective_role_for_everyone(
    db: Session, *, instance_visible_enabled: bool
) -> None:
    owner = add_user(db)
    viewer = add_user(db)
    stranger = add_user(db)
    admin = add_user(db, role=UserRole.ADMIN)

    mine = add_project(db, owner, name="mine")
    add_member(db, mine, viewer, ProjectRole.VIEWER)
    projects = (
        mine,
        add_project(db, owner, instance_visible=True, name="open"),
        add_project(db, owner, name="private"),
    )

    for caller in (owner, viewer, stranger, admin):
        clause = readable_projects_clause(
            caller, instance_visible_enabled=instance_visible_enabled
        )
        readable = set(db.scalars(select(Project.id).where(clause)))
        for candidate in projects:
            db.refresh(candidate)
            access = effective_role(
                caller, candidate, instance_visible_enabled=instance_visible_enabled
            )
            assert (candidate.id in readable) is (access.role is not None), (
                caller.username,
                candidate.name,
            )


def test_resolved_role_returns_the_role() -> None:
    assert resolved_role(_access(ProjectRole.EDITOR)) is ProjectRole.EDITOR


def test_resolved_role_raises_on_a_none_role() -> None:
    with pytest.raises(AssertionError):
        resolved_role(_access(None))


# --- require ----------------------------------------------------------------


@pytest.mark.parametrize("role", [ProjectRole.EDITOR, ProjectRole.OWNER])
def test_require_editor_passes_editor_and_owner(role: ProjectRole) -> None:
    require(_access(role), ProjectRole.EDITOR)


@pytest.mark.parametrize("role", [ProjectRole.VIEWER, None])
def test_require_editor_refuses_viewer_and_none_with_403(
    role: ProjectRole | None,
) -> None:
    with pytest.raises(ForbiddenError) as exc:
        require(_access(role), ProjectRole.EDITOR)

    assert exc.value.status_code == 403
    assert exc.value.detail == "You need the editor role on this project."


@pytest.mark.parametrize(
    ("role", "expected"),
    [(UserRole.ADMIN, True), (UserRole.MEMBER, False)],
    ids=["admin", "member"],
)
def test_is_admin_is_true_for_the_admin_role_only(
    role: UserRole, *, expected: bool
) -> None:
    assert is_admin(user(role=role)) is expected
