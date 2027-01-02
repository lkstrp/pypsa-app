"""Identity resolution: session cookie and auth-disabled mode."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.auth.sign_ins import find_user
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import User, UserRole, UserStatus, username_matches
from pypsa_app.backend.process_state import Holder
from pypsa_app.backend.settings import settings


def _lookup_auth_disabled_user_id() -> UUID | None:
    """Return the system user's id when auth is off, looked up once.

    Returns None when auth is enabled. The system user itself is created at boot
    by ensure_system_user; this only looks it up lazily, like the other getters,
    rather than being written in as a boot-time side effect.
    """
    if settings.auth_enabled:
        return None
    db = new_session()
    try:
        user = db.scalars(select(User).where(username_matches("system"))).first()
        return user.id if user else None
    finally:
        db.close()


auth_disabled_user_id: Holder[UUID | None] = Holder(_lookup_auth_disabled_user_id)


def get_auth_disabled_user() -> User | None:
    """Return the implicit caller when authentication is disabled.

    Only the id is cached; the row is re-read each call so a role change is
    never masked by a stale ORM object held across requests.
    """
    user_id = auth_disabled_user_id.current()
    if user_id is None:
        return None
    db = new_session()
    try:
        return db.get(User, user_id)
    finally:
        db.close()


def ensure_system_user(db: Session) -> User:
    """Return the system admin user, creating it if missing.

    Only callable when authentication is disabled.
    """
    if settings.auth_enabled:
        msg = "Cannot create system user when authentication is enabled"
        raise RuntimeError(msg)
    system_user = db.scalars(select(User).where(username_matches("system"))).first()
    if not system_user:
        system_user = User(
            username="system", role=UserRole.ADMIN, status=UserStatus.ACTIVE
        )
        db.add(system_user)
        db.commit()
        db.refresh(system_user)
    return system_user


def resolve_current_user(
    db: Session, secret: str | None, *, touch: bool = True
) -> User | None:
    """Return the signed-in user, or None when there is no valid identity."""
    disabled_user = get_auth_disabled_user()
    if disabled_user is not None:
        return disabled_user
    return find_user(db, secret, touch=touch) if secret else None
