"""Capture the config file a run launched with, as a text snapshot.

Read once at creation and never refreshed. Failures return None so a snapshot
can never break the run creation path.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.errors import ForbiddenError, NotFoundError
from pypsa_app.backend.workdir.paths import app_dir_file, is_study_run_configfile
from pypsa_app.backend.workdir.tree import resolve_workdir_file

if TYPE_CHECKING:
    from pypsa_app.backend.models import Project, Run


def capture_config_snapshot(project: Project, configfile: str | None) -> str | None:
    """Snapshot the config the run launches with, read from the project's tree.

    A missing, undecodable or unreadable file gives None, and so does an app-dir
    file that is not a study run's folded config. Any failure returns None and
    never breaks run creation.
    """
    if not configfile:
        return None
    # Only a study run's folded config is snapshotted from the app dir: it also
    # holds run credentials, which a caller-supplied configfile must never copy out.
    try:
        app_file = app_dir_file(project, configfile)
        if app_file is not None:
            if not is_study_run_configfile(configfile):
                return None
            return app_file.read_text()
    except (NotFoundError, OSError, UnicodeError):
        return None
    try:
        return resolve_workdir_file(project, configfile).read_text()
    except (NotFoundError, ForbiddenError, OSError, UnicodeError):
        return None


def read_config_snapshot(run: Run) -> str:
    """Return the config file snapshot captured when the run was created, or a 404."""
    if run.config_snapshot is None:
        msg = "No config snapshot for this run"
        raise NotFoundError(msg)
    return run.config_snapshot
