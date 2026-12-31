"""Shared user creation, auth-override, and admin lookup helpers for route tests."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import event, insert, select

from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.auth.password import hash_password
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    FederatedIdentity,
    LedgerEntry,
    LedgerKind,
    Project,
    ProjectMember,
    ProjectRole,
    User,
    UserRole,
    UserStatus,
)
from pypsa_app.backend.services.access.policy import Access

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.orm import Session


GOOD_PASSWORD = "correct-horse-battery"


def add_user(
    db: Session,
    *,
    username: str | None = None,
    role: UserRole = UserRole.MEMBER,
    status: UserStatus = UserStatus.ACTIVE,
    email: str | None = None,
    password: str | None = None,
    identity: tuple[str, str] | None = None,
) -> User:
    """A committed user with a unique username, active by default.

    ``password`` is hashed when given. ``identity`` is an ``(issuer, subject)`` pair.
    """
    user = User(
        username=username or f"u-{uuid.uuid4().hex[:8]}",
        role=role,
        status=status,
        email=email,
        password_hash=hash_password(password) if password is not None else None,
    )
    db.add(user)
    if identity is not None:
        db.flush()
        issuer, subject = identity
        db.add(FederatedIdentity(user_id=user.id, issuer=issuer, subject=subject))
    db.commit()
    db.refresh(user)
    return user


def signup_credits(db: Session) -> list[tuple[uuid.UUID, int]]:
    """The user id and amount of every ``SIGNUP`` ledger entry."""
    rows = db.execute(
        select(LedgerEntry.user_id, LedgerEntry.amount).where(
            LedgerEntry.kind == LedgerKind.SIGNUP
        )
    )
    return [(user_id, amount) for user_id, amount in rows]


def lose_username_race(db: Session, username: str) -> None:
    """Take ``username`` right before the session's next flush writes its rows."""

    @event.listens_for(db, "before_flush", once=True)
    def _take(session: Session, *_: object) -> None:
        session.execute(
            insert(User).values(
                username=username, role=UserRole.MEMBER, status=UserStatus.ACTIVE
            )
        )


def add_admin(db: Session, name: str = "admin") -> User:
    """A committed admin who can sign in with ``GOOD_PASSWORD``."""
    return add_user(
        db,
        username=name,
        role=UserRole.ADMIN,
        email=f"{name}@example.com",
        password=GOOD_PASSWORD,
    )


def add_alice(db: Session) -> User:
    """A committed member "alice" who can sign in with ``GOOD_PASSWORD``."""
    return add_user(
        db, username="alice", email="alice@example.com", password=GOOD_PASSWORD
    )


def seed_user(
    *,
    username: str | None = None,
    role: UserRole = UserRole.MEMBER,
    status: UserStatus = UserStatus.ACTIVE,
    email: str | None = None,
    password: str | None = None,
    identity: tuple[str, str] | None = None,
) -> uuid.UUID:
    """``add_user`` in its own session, for tests that hold none; returns the id."""
    with new_session() as session:
        return add_user(
            session,
            username=username,
            role=role,
            status=status,
            email=email,
            password=password,
            identity=identity,
        ).id


def authenticate_as(app: FastAPI, user: User) -> None:
    """Override the app's identity dependency to resolve as ``user``.

    Re-reads the row from its own session per call, like the real dependency
    does, so a status/role change committed mid-test is picked up rather than
    serving a stale detached instance.
    """
    user_id = user.id

    async def _override() -> User | None:
        with new_session() as session:
            return session.get(User, user_id)

    app.dependency_overrides[get_current_user_optional] = _override


def anonymous(app: FastAPI) -> None:
    """Override the app's identity dependency to resolve as no one."""

    async def _none() -> None:
        return None

    app.dependency_overrides[get_current_user_optional] = _none


def admin_user(db: Session) -> User:
    """The admin `engine_db` seeds (username "system")."""
    user = db.scalar(select(User).where(User.username == "system"))
    if user is None:
        msg = "engine_db did not seed the 'system' admin user"
        raise AssertionError(msg)
    return user


def add_project(
    db: Session,
    owner: User,
    *,
    instance_visible: bool = False,
    name: str = "proj",
) -> Project:
    """A committed project owned by ``owner``, who gets an OWNER membership row."""
    project = Project(
        name=name,
        instance_visible=instance_visible,
    )
    project.members.append(ProjectMember(user_id=owner.id, role=ProjectRole.OWNER))
    db.add(project)
    db.commit()
    db.refresh(project)
    return project


def add_member(
    db: Session, project: Project, user: User, role: ProjectRole = ProjectRole.VIEWER
) -> ProjectMember:
    """A committed membership row, giving ``user`` ``role`` on ``project``."""
    member = ProjectMember(project_id=project.id, user_id=user.id, role=role)
    db.add(member)
    db.commit()
    db.refresh(member)
    return member


def editor_access(
    project: Project, user: User | None = None, role: ProjectRole = ProjectRole.EDITOR
) -> Access:
    """An ``Access`` holding ``role`` (editor by default) on ``project``.

    Built directly, with a throwaway in-memory user when none is given.
    """
    return Access(user or User(username="access-user"), project, role=role)
