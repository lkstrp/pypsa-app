"""Which compute backends a user may run on, and which one a run request picks.

A leaf next to ``dispatch.py``: it imports no flow or task module, so the
turn payload builder can list a user's backends without pulling in dispatch.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import exists, select
from sqlalchemy.orm import selectinload

from pypsa_app.backend.errors import (
    ForbiddenError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.models import ComputeBackendRow, Meter, User, backend_allowlist
from pypsa_app.backend.schemas.backend import (
    BackendAllowlistUser,
    BackendPublicResponse,
    BackendResponse,
)
from pypsa_app.backend.services.access.policy import is_admin
from pypsa_app.backend.services.metering import prices
from pypsa_app.backend.services.metering.compute import meter_spec
from pypsa_app.backend.services.runs.compute.kinds.registry import kind_for
from pypsa_app.backend.settings import env_var, settings

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence

    from sqlalchemy.orm import Session


def backend_response(row: ComputeBackendRow) -> BackendResponse:
    """Return a backend row as the admin API reports it."""
    public = BackendPublicResponse.model_validate(row)
    spec = meter_spec(row)
    signup_closed = not _open_without_list(row.type)
    return BackendResponse.model_validate(
        {
            **public.model_dump(),
            "created_at": row.created_at,
            "updated_at": row.updated_at,
            "restricted": row.restricted,
            "signup_closed": signup_closed,
            "open_to_members": not row.restricted and not signup_closed,
            "priced": prices.backend_priced(spec.resource)
            if spec.meter is Meter.COMPUTE
            else None,
            "allowlist_users": sorted(
                (BackendAllowlistUser.model_validate(u) for u in row.allowlist_users),
                key=lambda user: user.username,
            ),
        }
    )


def _open_without_list(kind_name: str) -> bool:
    """Whether an unrestricted backend of this kind is open to unlisted members.

    Under open sign-up anyone can become a member, so only some kinds are.
    """
    if not settings.open_signup:
        return True
    kind = kind_for(kind_name)
    return kind is not None and kind.caps.open_to_signups


def admin_backends(db: Session) -> list[BackendResponse]:
    """Every registered compute backend by name, allowlists loaded."""
    rows = db.scalars(
        select(ComputeBackendRow)
        .options(selectinload(ComputeBackendRow.allowlist_users))
        .order_by(ComputeBackendRow.name)
    )
    return [backend_response(row) for row in rows]


def user_backends(db: Session, user: User) -> list[BackendPublicResponse]:
    """Return the backends ``user`` may run on, as the API reports them."""
    return [
        BackendPublicResponse.model_validate(row) for row in get_user_backends(user, db)
    ]


def get_user_backends(user: User, db: Session) -> Sequence[ComputeBackendRow]:
    """Return active backends available to the user.

    An admin gets all of them, a member those that list them and the unrestricted
    ones that open sign-up does not close (``_open_without_list``).
    """
    if is_admin(user):
        return db.scalars(
            select(ComputeBackendRow)
            .where(ComputeBackendRow.is_active.is_(True))
            .order_by(ComputeBackendRow.name)
        ).all()

    is_allowlisted_for_user = exists(
        select(backend_allowlist.c.backend_id).where(
            backend_allowlist.c.backend_id == ComputeBackendRow.id,
            backend_allowlist.c.user_id == user.id,
        )
    )
    rows = db.execute(
        select(ComputeBackendRow, is_allowlisted_for_user)
        .where(ComputeBackendRow.is_active.is_(True))
        .order_by(ComputeBackendRow.name)
    )
    return [
        row
        for row, listed in rows
        if listed or (not row.restricted and _open_without_list(row.type))
    ]


def default_backend(
    available: Sequence[ComputeBackendRow],
) -> ComputeBackendRow | None:
    """Return the backend a run lands on when the request names none.

    The one the backends file marks `default: true` when the user may run on
    it, else the only one when there is one, else the implicit-default kind
    (the local sentinel). A choice among several other backends has no default.
    """
    flagged = next((b for b in available if b.is_default), None)
    if flagged is not None:
        return flagged
    if len(available) == 1:
        return available[0]
    return next((b for b in available if _implicit_default(b)), None)


def _implicit_default(row: ComputeBackendRow) -> bool:
    kind = kind_for(row.type)
    return kind is not None and kind.caps.implicit_default


def _no_backend_reason() -> str:
    """Tell apart a user without access, no run backend and no execution at all."""
    if settings.runs_enabled:
        return "No execution backend is available to you. Ask an admin for access"
    if settings.exec_active:
        return (
            "No run backend is configured on this server. An operator turns on "
            f"{env_var('runs.local_enabled')} or declares one in the backends file, "
            "see docs/backends.md"
        )
    return (
        "Code execution is off on this server. An operator turns it on by choosing "
        "a runtime with EXEC_RUNTIME in the compose environment "
        f"({env_var('runs.exec_runtime')}), see docs/runs.md"
    )


def select_backend(
    available: Sequence[ComputeBackendRow],
    *,
    backend_id: uuid.UUID | None = None,
    name: str | None = None,
) -> ComputeBackendRow:
    """Pick the requested backend out of ``available``, or the default.

    ``backend_id`` is the human route's pick, ``name`` the assistant's. One
    that ``available`` does not hold is refused as inaccessible, whether it
    exists for someone else or not at all.
    """
    if backend_id is not None and name is not None:
        msg = "pass backend_id or name, not both"
        raise ValueError(msg)
    if not available:
        raise UnavailableError(_no_backend_reason())

    if backend_id is not None or name is not None:
        backend = next(
            (
                b
                for b in available
                if (b.id == backend_id if backend_id is not None else b.name == name)
            ),
            None,
        )
        if backend is None:
            msg = "You don't have access to the requested backend"
            raise ForbiddenError(msg)
        return backend

    backend = default_backend(available)
    if backend is None:
        msg = "A backend is required when multiple backends are available"
        raise UnprocessableError(msg)
    return backend


__all__ = [
    "admin_backends",
    "backend_response",
    "default_backend",
    "get_user_backends",
    "select_backend",
    "user_backends",
]
