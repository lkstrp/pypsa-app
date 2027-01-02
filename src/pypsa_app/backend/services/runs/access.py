"""Whether a run's submitter may still have it launched."""

from sqlalchemy.orm import Session

from pypsa_app.backend.models import ProjectRole, Run, User
from pypsa_app.backend.services.access.resolve import holds_role
from pypsa_app.backend.services.runs.backends import get_user_backends


def may_launch(db: Session, run: Run) -> bool:
    """Whether the run's user is still an editor who may use its backend."""
    user = db.get(User, run.user_id) if run.user_id is not None else None
    return (
        user is not None
        and holds_role(db, user, run.project_id, ProjectRole.EDITOR)
        and any(b.id == run.backend_id for b in get_user_backends(user, db))
    )


__all__ = ["may_launch"]
