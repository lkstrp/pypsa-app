"""Users service: admin list/stats/create/role/approve/reset/disable/enable/delete."""

import logging
from uuid import UUID

from sqlalchemy import delete, exists, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypsa_app.backend.auth.password import hash_password
from pypsa_app.backend.auth.sign_ins import end_user_sign_ins, lock_user
from pypsa_app.backend.errors import ConflictError, NotFoundError, UnprocessableError
from pypsa_app.backend.listing import (
    FieldMap,
    FieldSpec,
    apply_filter_to_query,
    apply_pagination,
    each,
    enum_coercer,
    list_meta,
)
from pypsa_app.backend.models import (
    AgentSession,
    ComputeBackendRow,
    EmailTemplate,
    LedgerEntry,
    LedgerKind,
    ProjectMember,
    ProjectRole,
    User,
    UserRole,
    UserStatus,
    email_matches,
    username_matches,
)
from pypsa_app.backend.schemas.auth import (
    UserCreate,
    UserListResponse,
    UserResponse,
)
from pypsa_app.backend.schemas.backend import BackendResponse
from pypsa_app.backend.schemas.common import (
    FilteredListParams,
    ListMeta,
    MessageResponse,
)
from pypsa_app.backend.services.access.audit import audit_backend_event
from pypsa_app.backend.services.access.policy import is_admin
from pypsa_app.backend.services.accounts.creation import add_account
from pypsa_app.backend.services.accounts.email_outbox import queue_email
from pypsa_app.backend.services.accounts.reset_links import end_reset_links
from pypsa_app.backend.services.documents import service as documents
from pypsa_app.backend.services.metering.queries import balances, no_limit_users
from pypsa_app.backend.services.runs.backends import backend_response
from pypsa_app.backend.settings import current

logger = logging.getLogger(__name__)

_USER_NOT_FOUND = "User not found"

_USER_FIELD_MAP: FieldMap = {
    "role": FieldSpec(User.role, each(enum_coercer(UserRole))),
    "status": FieldSpec(User.status, each(enum_coercer(UserStatus))),
}


def _lock_is_last_admin(db: Session, user: User) -> bool:
    """Lock every admin until commit, then say if only ``user`` can still act as one.

    An admin counts while active and able to sign in, which needs a password.
    Refreshes ``user``, and raises 404 when it was deleted in the meantime.
    """
    # key_share keeps inserts that reference an admin, such as a new run, from waiting.
    admins = db.scalars(
        select(User)
        .where(User.role == UserRole.ADMIN)
        .order_by(User.id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    ).all()
    if db.get(User, user.id, populate_existing=True) is None:
        raise NotFoundError(_USER_NOT_FOUND)
    if not is_admin(user) or user.status != UserStatus.ACTIVE:
        return False

    return not any(
        a.id != user.id
        and a.status == UserStatus.ACTIVE
        and a.password_hash is not None
        for a in admins
    )


def user_response(user: User) -> UserResponse:
    """Return a user row as the API reports it."""
    return UserResponse.model_validate(user)


def list_users_page(db: Session, filters: FilteredListParams) -> UserListResponse:
    """List users with pagination, an optional role filter, and text search."""
    query = select(User)

    query = apply_filter_to_query(
        query,
        filters.filter_q,
        _USER_FIELD_MAP,
        text_fields=(User.username, User.email),
    )

    users_query, total = apply_pagination(
        query,
        User,
        filters,
        session=db,
        allowed_sort_fields={"created_at", "username", "email", "last_login", "role"},
    )
    users = db.scalars(users_query).all()
    data = [user_response(u) for u in users]
    if current().billing.enabled:
        ids = [u.id for u in users]
        held = balances(db, ids)
        unlimited = no_limit_users(db, ids)
        for item in data:
            item.balance = held.get(item.id, 0)
            item.no_limit = item.id in unlimited

    return UserListResponse(
        data=data,
        meta=ListMeta.model_validate(list_meta(total, filters, len(users))),
    )


def create_user(db: Session, body: UserCreate, *, actor: User) -> User:
    """Create an active user with a password."""
    if db.scalar(select(User.id).where(username_matches(body.username))) is not None:
        msg = "Username already taken"
        raise ConflictError(msg)
    if body.email is not None and (
        db.scalar(select(User.id).where(email_matches(body.email))) is not None
    ):
        msg = "Email already taken"
        raise ConflictError(msg)

    user = User(
        username=body.username,
        email=body.email,
        email_confirmed=body.email is not None,
        role=body.role,
        status=UserStatus.ACTIVE,
        avatar_url=body.avatar_url,
        password_hash=hash_password(body.password),
    )
    try:
        add_account(db, user)
        db.commit()
    except IntegrityError as e:
        db.rollback()
        msg = "Username or email already taken"
        raise ConflictError(msg) from e
    db.refresh(user)

    logger.info(
        "User created: %s (role=%s) by %s",
        user.username,
        body.role,
        actor.username,
    )
    return user


def update_role(db: Session, user: User, role: UserRole, *, actor: User) -> User:
    """Change a user's role, guarding against orphaning admin access."""
    if role != UserRole.ADMIN and _lock_is_last_admin(db, user):
        msg = "Cannot demote the last admin"
        raise ConflictError(msg)
    if user.id == actor.id and role != UserRole.ADMIN:
        msg = "Cannot remove your own admin role"
        raise UnprocessableError(msg)

    old_role = user.role
    user.role = role
    db.commit()
    db.refresh(user)

    logger.info(
        "User role updated: %s (%s -> %s) by %s",
        user.username,
        old_role,
        user.role,
        actor.username,
    )

    return user


def approve_user(db: Session, user: User, *, actor: User) -> User:
    """Approve a pending user, moving it to active. Role is untouched."""
    if user.status != UserStatus.PENDING:
        msg = f"User is not pending approval (current status: {user.status.value})"
        raise UnprocessableError(msg)

    user.status = UserStatus.ACTIVE
    if user.email:
        queue_email(db, EmailTemplate.ACCOUNT_APPROVED, ref_id=user.id)
    db.commit()
    db.refresh(user)

    logger.info("User approved: %s by %s", user.username, actor.username)

    return user


def reset_password(db: Session, user: User, password: str, *, actor: User) -> None:
    """Set a user's password, end their sign-ins and reset links, in one transaction.

    No current password needed, this is an admin act.
    """
    password_hash = hash_password(password)
    locked = _lock_user_or_raise(db, user.id)
    locked.password_hash = password_hash
    end_user_sign_ins(db, locked.id)
    end_reset_links(db, locked.id)
    db.commit()

    logger.info("Password reset for %s by %s", locked.username, actor.username)


def disable_user(db: Session, user: User, *, actor: User) -> User:
    """Block a user's login, end their sign-ins and reset links, in one transaction.

    Also serves as reject.
    """
    # Admins first, so two admins disabling each other lock in the same order.
    if _lock_is_last_admin(db, user):
        msg = "Cannot disable the last admin"
        raise ConflictError(msg)
    locked = _lock_user_or_raise(db, user.id)
    if locked.id == actor.id:
        msg = "Cannot disable your own account"
        raise UnprocessableError(msg)

    locked.status = UserStatus.DISABLED
    end_user_sign_ins(db, locked.id)
    end_reset_links(db, locked.id)
    db.commit()
    db.refresh(locked)

    logger.info("User disabled: %s by %s", locked.username, actor.username)
    return locked


def enable_user(db: Session, user: User, *, actor: User) -> User:
    """Return a disabled user to active. Role is untouched."""
    if user.status != UserStatus.DISABLED:
        msg = f"User is not disabled (current status: {user.status.value})"
        raise UnprocessableError(msg)

    user.status = UserStatus.ACTIVE
    db.commit()
    db.refresh(user)

    logger.info("User enabled: %s by %s", user.username, actor.username)
    return user


def _sole_owned_project_count(db: Session, user: User) -> int:
    """How many projects ``user`` is the only OWNER member of.

    Ownership lives only in ``project_members`` now, so this is the whole
    check, a project where ``user`` holds the OWNER role and no other row
    shares it.
    """
    owned = db.scalars(
        select(ProjectMember.project_id).where(
            ProjectMember.user_id == user.id, ProjectMember.role == ProjectRole.OWNER
        )
    ).all()
    if not owned:
        return 0

    other_owner_project_ids = set(
        db.scalars(
            select(ProjectMember.project_id).where(
                ProjectMember.project_id.in_(owned),
                ProjectMember.user_id != user.id,
                ProjectMember.role == ProjectRole.OWNER,
            )
        ).all()
    )
    sole_owned_ids = [p for p in owned if p not in other_owner_project_ids]
    return len(sole_owned_ids)


_CREDIT_KINDS = (LedgerKind.SIGNUP, LedgerKind.TOPUP, LedgerKind.GRANT)
_HAS_USAGE = "User has usage history and cannot be deleted"


def delete_user(db: Session, user: User, *, actor: User) -> MessageResponse:
    """Delete a user and their unused credit.

    Refuses for the last admin, once they used something, or while they still own a
    project outright.
    """
    if user.id == actor.id:
        msg = "Cannot delete yourself"
        raise UnprocessableError(msg)
    if _lock_is_last_admin(db, user):
        msg = "Cannot delete the last admin"
        raise ConflictError(msg)

    beyond_credit = exists().where(
        LedgerEntry.user_id == user.id, LedgerEntry.kind.not_in(_CREDIT_KINDS)
    )
    if db.scalar(select(beyond_credit)):
        raise ConflictError(_HAS_USAGE)

    still_owned = _sole_owned_project_count(db, user)
    if still_owned:
        msg = f"User still owns {still_owned} project(s)"
        raise ConflictError(msg)

    username = user.username
    # The cascade that removes their chats would leave the unlisted documents behind.
    sessions = select(AgentSession.id).where(AgentSession.user_id == user.id)
    for session_id in db.scalars(sessions).all():
        documents.delete_unlisted_of_session(db, session_id)
    # Only the credit kinds, so usage booked since the check still blocks the delete
    # through its foreign key.
    db.execute(
        delete(LedgerEntry).where(
            LedgerEntry.user_id == user.id, LedgerEntry.kind.in_(_CREDIT_KINDS)
        )
    )
    try:
        db.delete(user)
        db.commit()
    except IntegrityError as e:
        db.rollback()
        raise ConflictError(_HAS_USAGE) from e

    logger.info("User deleted: %s by %s", username, actor.username)

    return MessageResponse(message=f"User {username} deleted successfully")


def _lock_user_or_raise(db: Session, user_id: UUID) -> User:
    """Lock and re-read a user, refusing with 404 if it is gone."""
    user = lock_user(db, user_id)
    if user is None:
        raise NotFoundError(_USER_NOT_FOUND)
    return user


def get_user_or_raise(db: Session, user_id: UUID) -> User:
    """Fetch a user by id, refusing with 404 if it does not exist."""
    user = db.get(User, user_id)
    if user is None:
        raise NotFoundError(_USER_NOT_FOUND)
    return user


def set_backend_allowlist(
    db: Session,
    backend: ComputeBackendRow,
    *,
    restricted: bool,
    user_ids: list[UUID],
    actor: User,
) -> BackendResponse:
    """Replace ``backend``'s restriction and its whole allowlist atomically.

    An unknown id 404s before anything is written. An empty list leaves a
    restricted backend to admins, and an open one keeps the list it is sent.
    The audit event fires only when the flag or the set actually changed.
    """
    # The ORM writes only the difference to the loaded list, so two overlapping saves
    # would mix unless each loads it under the lock.
    db.refresh(backend, with_for_update=True)
    db.expire(backend, ["allowlist_users"])

    unique_ids = list(dict.fromkeys(user_ids))
    users = [get_user_or_raise(db, user_id) for user_id in unique_ids]

    current_ids = {user.id for user in backend.allowlist_users}
    new_ids = set(unique_ids)
    added = new_ids - current_ids
    removed = current_ids - new_ids

    flag_changed = backend.restricted != restricted

    backend.restricted = restricted
    backend.allowlist_users = users
    db.commit()
    db.refresh(backend)

    if flag_changed or added or removed:
        audit_backend_event(
            "backend.allowlist_changed",
            actor=actor,
            backend=backend,
            restricted=str(restricted).lower(),
            added=",".join(str(user_id) for user_id in sorted(added)),
            removed=",".join(str(user_id) for user_id in sorted(removed)),
        )

    return backend_response(backend)
