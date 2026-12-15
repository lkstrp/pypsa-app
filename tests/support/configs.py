"""Config rows for tests that start runs from one."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Config, ConfigRevision
from pypsa_app.backend.services.configs import resolve

if TYPE_CHECKING:
    import pytest
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, User

SHA = "a" * 40


def set_change(path: str, value: object) -> dict[str, Any]:
    """A draft change setting `path` to `value`."""
    return {"path": path, "op": "set", "value": value}


def unset_change(path: str) -> dict[str, Any]:
    """A draft change returning `path` to its base value."""
    return {"path": path, "op": "unset"}


def stub_workflow_files(
    monkeypatch: pytest.MonkeyPatch, files: dict[tuple[str, str], str] | None = None
) -> dict[tuple[str, str], str]:
    """Serve the `git show` read of the workflow default from `(sha, path)` keys.

    For a fake checkout, which has no commit for git to read. Returns the dict, so a
    test can add files after the patch.
    """
    store = {} if files is None else files
    monkeypatch.setattr(
        resolve, "show_file", lambda _project, sha, path: store.get((sha, path))
    )
    return store


def add_config(
    db: Session, project: Project, user: User | None = None, name: str = "main"
) -> Config:
    """A config with an empty draft, on a project pinned to a workflow sha.

    The run's revision is cut at dispatch, so none is stored here.
    """
    if project.workflow_sha is None:
        project.workflow_sha = SHA
    config = Config(
        project_id=project.id,
        name=name,
        draft=[],
        draft_version=0,
        created_by=user.id if user is not None else None,
    )
    db.add(config)
    db.commit()
    return config


def add_config_for(project_id: str, name: str = "main") -> None:
    """A config on a project made over the API, in its own session, once."""
    with new_session() as db:
        exists = db.scalar(
            select(Config.id).where(
                Config.project_id == uuid.UUID(project_id), Config.name == name
            )
        )
        if exists is None:
            db.add(
                Config(
                    project_id=uuid.UUID(project_id),
                    name=name,
                    draft=[],
                    draft_version=0,
                )
            )
            db.commit()


def add_revision(
    db: Session,
    config: Config,
    change_set: list[dict[str, Any]] | None = None,
    *,
    base: ConfigRevision | None = None,
    sha: str = SHA,
    number: int = 1,
) -> ConfigRevision:
    """A stored revision of `config`, flushed so its id is set."""
    revision = ConfigRevision(
        config_id=config.id,
        number=number,
        change_set=change_set or [],
        base_revision_id=base.id if base is not None else None,
        workflow_sha=sha,
        created_by_kind="user",
    )
    db.add(revision)
    db.flush()
    return revision


def add_run_revision(db: Session, project: Project) -> ConfigRevision:
    """An empty revision of the project's `main` config, for a run row to pin."""
    config = db.scalar(
        select(Config).where(Config.project_id == project.id, Config.name == "main")
    ) or add_config(db, project)
    number = 1 + len(
        list(
            db.scalars(
                select(ConfigRevision.id).where(ConfigRevision.config_id == config.id)
            )
        )
    )
    return add_revision(db, config, sha=project.workflow_sha or SHA, number=number)
