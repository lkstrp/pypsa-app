"""Authentication dependencies: the current user, an active user, an admin."""

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from pypsa_app.backend.api.cookies import request_session_id
from pypsa_app.backend.api.deps.db import get_db
from pypsa_app.backend.auth.authenticate import resolve_current_user
from pypsa_app.backend.errors import ForbiddenError
from pypsa_app.backend.models import User
from pypsa_app.backend.services.access.policy import is_admin
from pypsa_app.backend.services.accounts.auth import require_active


def get_current_user_optional(
    request: Request,
    db: Session = Depends(get_db),
) -> User | None:
    """Return the authenticated user, or None when there is no valid identity.

    Passes through the 503 `UnavailableError` resolve_current_user raises on a
    session store outage. Identity is resolved once per request and only the
    user *id* is cached on request.state, so a second call (a route dependency
    after the rate-limit middleware) re-reads the row from its own session
    rather than handing back a detached one from a session that has since
    closed.
    """
    if hasattr(request.state, "user_id"):
        user_id = request.state.user_id
        return db.get(User, user_id) if user_id is not None else None

    user = resolve_current_user(db, request_session_id(request))
    request.state.user_id = user.id if user is not None else None
    return user


def get_active_user(
    user: User | None = Depends(get_current_user_optional),
) -> User:
    """Require an active (ACTIVE status) user. Raises 401/403."""
    return require_active(user)


def require_admin(
    user: User | None = Depends(get_current_user_optional),
) -> User:
    """Require an active instance admin. Raises 401/403."""
    user = require_active(user)
    if not is_admin(user):
        msg = "You don't have permission to perform this action."
        raise ForbiddenError(msg)
    return user
