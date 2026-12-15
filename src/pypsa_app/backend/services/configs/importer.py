"""The one-time import of a checkout's config file as a config."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from knowledge import GENERIC_CONFIG
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import ForbiddenError, NotFoundError
from pypsa_app.backend.models import Project
from pypsa_app.backend.services.configs import service
from pypsa_app.backend.services.configs.fold import leaf_diff
from pypsa_app.backend.services.configs.resolve import workflow_default
from pypsa_app.backend.workdir import paths as workdir_paths
from pypsa_app.backend.workdir.tree import resolve_workdir_file
from pypsa_app.backend.workflows.config import first_present
from pypsa_app.backend.workflows.profile import profile_for_project

if TYPE_CHECKING:
    import uuid


def _load(project: Project, rel: str) -> Any:
    """The YAML at `rel`, None when it resolves out of the checkout."""
    try:
        path = resolve_workdir_file(project, rel)
    except (ForbiddenError, NotFoundError):
        return None
    return yaml.safe_load(path.read_text())


def import_checkout_config(project_id: uuid.UUID) -> None:
    """Import the checkout's installed config file once, as a config named after it.

    A missing file or a taken name only stamps `config_imported_at`.
    """
    with new_session() as db:
        project = db.get(Project, project_id)
        if project is None or project.config_imported_at is not None:
            return
        profile = profile_for_project(project)
        layout = profile.config if profile else GENERIC_CONFIG
        root = workdir_paths.project_dir(project)
        name: str | None = None
        changes: list[dict[str, Any]] = []
        if project.workflow_sha is not None:
            rel = first_present(root, layout.installed)
            loaded = _load(project, rel) if rel else None
            if rel and isinstance(loaded, dict):
                _, default = workflow_default(project, project.workflow_sha)
                name = Path(rel).stem
                changes = [
                    {"path": d.path, "op": "set", "value": d.current}
                    for d in leaf_diff(loaded, default)
                ]
        service.import_config(db, project, name, changes)
