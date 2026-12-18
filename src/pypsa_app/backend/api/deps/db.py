"""Request-scoped infrastructure handles: database session, session log, scratch dir."""

from collections.abc import Generator
from pathlib import Path as FsPath
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from pypsa_app.backend.database import new_session
from pypsa_app.backend.services.assistant.session_log import SessionLog
from pypsa_app.backend.settings import settings


def get_db() -> Generator[Session]:
    """FastAPI dependency for database sessions."""
    db = new_session()
    try:
        yield db
    finally:
        db.close()


def release_db(db: Session) -> None:
    """Close the request's session once a long-lived streaming route has authorized.

    Yield-dependency teardown waits for the response to end, so a stream would
    otherwise hold a pooled connection, idle in transaction, until the client
    disconnects. Read every value the stream needs before calling this; the
    teardown's later close is a no-op.
    """
    db.close()


def get_session_log(request: Request) -> SessionLog:
    """Return the session log, set on ``app.state`` by ``create_app``."""
    log: SessionLog = request.app.state.session_log
    return log


def get_scratch_dir() -> FsPath:
    """Return the installed settings' scratch directory for per-request temp files."""
    return settings.scratch_path


ScratchDir = Annotated[FsPath, Depends(get_scratch_dir)]
