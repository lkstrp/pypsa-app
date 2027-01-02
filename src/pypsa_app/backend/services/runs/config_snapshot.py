"""The config file a run launched with, as a text snapshot.

Read once at creation and never refreshed.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import TYPE_CHECKING

import yaml

from boundedyaml import YamlBudgetError, load_yaml, read_bounded
from pypsa_app.backend.errors import (
    ForbiddenError,
    NotFoundError,
    UnprocessableError,
)
from pypsa_app.backend.workdir.tree import open_workdir_file

if TYPE_CHECKING:
    from pypsa_app.backend.models import Project, Run


def read_run_config(project: Project, configfile: str | None) -> str | None:
    """Return the exact text of the config a run is to read, None without one.

    Raises `UnprocessableError` for a file that is missing, unreadable, not UTF-8,
    hidden, which keeps the app's own files out of a run, or over the YAML limits.
    A file with a YAML error is returned, Snakemake reports it.
    """
    if not configfile:
        return None
    name = PurePosixPath(configfile).name if configfile[0] == "/" else configfile
    try:
        with open_workdir_file(project, configfile) as handle:
            text = read_bounded(handle).decode()
        load_yaml(text)
    except (NotFoundError, ForbiddenError, OSError, ValueError) as exc:
        msg = f"The config file {name} could not be read as a UTF-8 file of the project"
        raise UnprocessableError(msg) from exc
    except YamlBudgetError as exc:
        msg = f"The config file {name} is too large to load: {exc}"
        raise UnprocessableError(msg) from exc
    except yaml.YAMLError:
        pass
    return text


def read_config_snapshot(run: Run) -> str:
    """Return the config file snapshot captured when the run was created, or a 404."""
    if run.config_snapshot is None:
        msg = "No config snapshot for this run"
        raise NotFoundError(msg)
    return run.config_snapshot
