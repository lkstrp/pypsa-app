"""A signed-in project member, and the ways they lose access to the project."""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

from pypsa_app.backend.api.cookies import session_cookie_name
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Project, ProjectRole, User
from pypsa_app.backend.services.accounts.auth import sign_out
from pypsa_app.backend.services.accounts.users import disable_user, reset_password
from pypsa_app.backend.services.projects.members import remove_member
from tests.support.sign_ins import sign_in
from tests.support.users import (
    GOOD_PASSWORD,
    add_member,
    add_project,
    add_user,
    admin_user,
    editor_access,
)

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

LOSSES = ("removed", "disabled", "signed_out", "password_reset")


class Member(NamedTuple):
    user: User
    project: Project
    secret: str

    @property
    def cookies(self) -> dict[str, str]:
        return {session_cookie_name(): self.secret}


def signed_in_member(db: Session) -> Member:
    """A viewer of another user's project, signed in with a real sign-in."""
    user = add_user(db, password=GOOD_PASSWORD)
    project = add_project(db, add_user(db))
    add_member(db, project, user)
    return Member(user, project, sign_in(user.id))


def remove_from_project(db: Session, project: Project, user: User) -> None:
    """Remove ``user`` from ``project`` the way one of its owners does."""
    owner = editor_access(project, role=ProjectRole.OWNER)
    remove_member(db, owner, user_id=user.id)


def lose_access(
    how: str, project_id: uuid.UUID, user_id: uuid.UUID, secret: str
) -> None:
    """Take the member's access away as ``how``, one of ``LOSSES``, says."""
    with new_session() as db:
        admin = admin_user(db)
        user = db.get_one(User, user_id)
        match how:
            case "removed":
                remove_from_project(db, db.get_one(Project, project_id), user)
            case "disabled":
                disable_user(db, user, actor=admin)
            case "signed_out":
                sign_out(db, secret)
            case "password_reset":
                reset_password(db, user, f"{GOOD_PASSWORD}-new", actor=admin)
            case _:
                raise ValueError(how)
