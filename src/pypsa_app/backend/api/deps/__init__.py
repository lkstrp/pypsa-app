"""FastAPI dependencies."""

from pypsa_app.backend.api.deps.access import (
    Authorized,
    NetworkPath,
    RecordDir,
    admin_backend,
    admin_user,
    require_editable_session,
    require_map,
    require_project,
    require_record,
    require_report,
    require_run,
    resolve_body_project,
)
from pypsa_app.backend.api.deps.auth import (
    get_active_user,
    get_current_user_optional,
    require_admin,
)
from pypsa_app.backend.api.deps.db import (
    ScratchDir,
    get_db,
    get_scratch_dir,
    get_session_log,
    release_db,
)
from pypsa_app.backend.api.deps.run_token import (
    StoreCaller,
    require_run_token,
    require_run_token_or_session,
    require_store_upload,
)

__all__ = [
    "Authorized",
    "NetworkPath",
    "RecordDir",
    "ScratchDir",
    "StoreCaller",
    "admin_backend",
    "admin_user",
    "get_active_user",
    "get_current_user_optional",
    "get_db",
    "get_scratch_dir",
    "get_session_log",
    "release_db",
    "require_admin",
    "require_editable_session",
    "require_map",
    "require_project",
    "require_record",
    "require_report",
    "require_run",
    "require_run_token",
    "require_run_token_or_session",
    "require_store_upload",
    "resolve_body_project",
]
