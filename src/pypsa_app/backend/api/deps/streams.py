"""The access gate of a response that streams on after its request was authorized."""

from uuid import UUID

from fastapi import Request

from pypsa_app.backend.api.cookies import request_sign_in_secret
from pypsa_app.backend.auth.authenticate import resolve_current_user
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.services.access.resolve import holds_role
from pypsa_app.backend.services.access.stream_gate import StreamGate


def stream_gate(request: Request, user_id: UUID, project_id: UUID) -> StreamGate:
    """Return a gate that holds while the request's sign-in can read the project."""
    secret = request_sign_in_secret(request)

    def check() -> bool:
        with new_session() as db:
            # An open tab is not use of the sign-in, so its idle limit still runs.
            user = resolve_current_user(db, secret, touch=False)
            return (
                user is not None
                and user.id == user_id
                and holds_role(db, user, project_id, ProjectRole.VIEWER)
            )

    return StreamGate(
        check, subject={"user_id": str(user_id), "project_id": str(project_id)}
    )


__all__ = ["stream_gate"]
