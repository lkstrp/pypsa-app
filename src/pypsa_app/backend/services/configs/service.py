"""The config lifecycle: lookup, drafts, revisions and deletion.

Reads need VIEWER, writes EDITOR. A draft write publishes the draft-changed signal.
"""

from __future__ import annotations

import copy
import json
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from pypsa_app.backend import jobs_nudge
from pypsa_app.backend.errors import (
    ConflictError,
    NotFoundError,
    UnprocessableError,
)
from pypsa_app.backend.models import (
    Config,
    ConfigRevision,
    ProjectRole,
    Run,
)
from pypsa_app.backend.models.base import utcnow
from pypsa_app.backend.services.access import policy
from pypsa_app.backend.services.configs.fold import validate_change
from pypsa_app.backend.services.configs.resolve import (
    Resolution,
    resolve_draft,
    resolve_revision,
)
from pypsa_app.backend.workdir.paths import WorkflowNotReadyError

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.services.access.policy import Access

AuthorKind = Literal["user", "assistant"]
MAX_NAME_CHARS = 100


@dataclass(frozen=True)
class ConfigView:
    """A config with what the API shows of it."""

    config: Config
    # None while the project has no workflow.
    resolution: Resolution | None
    base_name: str | None
    newest_revision: int | None


def _check_name(name: str) -> None:
    if not 1 <= len(name) <= MAX_NAME_CHARS or not name.isprintable() or "/" in name:
        msg = (
            f"A config name is 1 to {MAX_NAME_CHARS} printable characters "
            "without a slash"
        )
        raise UnprocessableError(msg)
    try:
        uuid.UUID(name)
    except ValueError:
        return
    msg = "A config name must not look like an id"
    raise UnprocessableError(msg)


def _entry(
    change: dict[str, Any], kind: str, author: uuid.UUID | None
) -> dict[str, Any]:
    validate_change(change["path"], change["op"], change.get("value"))
    entry: dict[str, Any] = {"path": change["path"], "op": change["op"]}
    if change["op"] == "set":
        entry["value"] = change.get("value")
    entry.update(
        author_kind=kind,
        author_id=str(author) if author else None,
        written_at=utcnow().isoformat(),
    )
    return entry


def _owned(access: Access, config: Config) -> None:
    if config.project_id != access.project.id:
        msg = "This config does not exist"
        raise NotFoundError(msg)


def _lock(db: Session, access: Access, config: Config) -> Config:
    """The config row, re-read under `SELECT ... FOR UPDATE`."""
    _owned(access, config)
    locked = db.scalars(
        select(Config)
        .where(Config.id == config.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()
    if locked is None:
        msg = "This config does not exist"
        raise NotFoundError(msg)
    return locked


def _newest(db: Session, config_id: uuid.UUID) -> ConfigRevision | None:
    return db.scalars(
        select(ConfigRevision)
        .where(ConfigRevision.config_id == config_id)
        .order_by(ConfigRevision.number.desc())
        .limit(1)
    ).first()


def newest_numbers(db: Session, config_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
    """The newest revision number of each of `config_ids` that has one."""
    rows = db.execute(
        select(ConfigRevision.config_id, func.max(ConfigRevision.number))
        .where(ConfigRevision.config_id.in_(config_ids))
        .group_by(ConfigRevision.config_id)
    )
    return dict(rows.tuples().all())


def list_configs(db: Session, access: Access) -> list[Config]:
    """The project's configs by name."""
    policy.require(access, ProjectRole.VIEWER)
    return list(
        db.scalars(
            select(Config)
            .where(Config.project_id == access.project.id)
            .order_by(Config.name)
        )
    )


def find_config(db: Session, project: Project, ref: str) -> Config:
    """The project's config with id `ref` or, failing that, name `ref`."""
    config = None
    try:
        config = db.get(Config, uuid.UUID(ref))
    except ValueError:
        config = db.scalars(
            select(Config).where(Config.project_id == project.id, Config.name == ref)
        ).first()
    if config is None or config.project_id != project.id:
        msg = "This config does not exist"
        raise NotFoundError(msg)
    return config


def get_config(db: Session, access: Access, config: Config) -> ConfigView:
    """The config with its resolved values, base and newest revision number."""
    policy.require(access, ProjectRole.VIEWER)
    _owned(access, config)
    resolution = (
        resolve_draft(db, config) if access.project.workflow_sha is not None else None
    )
    base = (
        db.get(Config, config.based_on_config_id) if config.based_on_config_id else None
    )
    newest = _newest(db, config.id)
    return ConfigView(
        config,
        resolution,
        base.name if base else None,
        newest.number if newest else None,
    )


def create_config(
    db: Session, access: Access, name: str, based_on: str | None
) -> Config:
    """A config with an empty draft, based on the workflow default or another config."""
    policy.require(access, ProjectRole.EDITOR)
    _check_name(name)
    base_id = None
    if based_on is not None:
        try:
            base = find_config(db, access.project, based_on)
        except NotFoundError:
            msg = f"The config {based_on} to base this on is not in this project"
            raise UnprocessableError(msg) from None
        if _newest(db, base.id) is None:
            msg = f"The config {base.name} has no saved version to base this on"
            raise UnprocessableError(msg)
        base_id = base.id
    config = Config(
        project_id=access.project.id,
        name=name,
        based_on_config_id=base_id,
        draft=[],
        draft_version=0,
        created_by=access.user.id,
    )
    db.add(config)
    _commit_unique(db, name)
    return config


def import_config(
    db: Session, project: Project, name: str | None, changes: list[dict[str, Any]]
) -> Config | None:
    """Stamp the project's one-time import and add the imported config, if any.

    A None `name`, or one already taken in the project, stamps alone.
    """
    project.config_imported_at = utcnow()
    config = None
    taken = name is None or db.scalar(
        select(Config.id).where(Config.project_id == project.id, Config.name == name)
    )
    if not taken:
        draft = [_entry(change, "import", None) for change in changes]
        config = Config(
            project_id=project.id,
            name=name,
            based_on_config_id=None,
            draft=draft,
            draft_version=1 if draft else 0,
        )
        db.add(config)
    db.commit()
    return config


def _commit_unique(db: Session, name: str) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        msg = f"A config named {name} already exists in this project"
        raise ConflictError(msg) from None


def rename_config(db: Session, access: Access, config: Config, name: str) -> Config:
    """Rename the config."""
    policy.require(access, ProjectRole.EDITOR)
    _owned(access, config)
    _check_name(name)
    config.name = name
    _commit_unique(db, name)
    return config


def delete_config(db: Session, access: Access, config: Config) -> None:
    """Delete the config and its revisions unless a run pins one or another config
    is based on it."""
    policy.require(access, ProjectRole.EDITOR)
    config = _lock(db, access, config)
    revisions = list(
        db.scalars(select(ConfigRevision).where(ConfigRevision.config_id == config.id))
    )
    pinned = db.scalars(
        select(Run.id)
        .where(Run.config_revision_id.in_([r.id for r in revisions]))
        .limit(1)
    ).first()
    if pinned is not None:
        msg = "A run used this config, so it cannot be deleted"
        raise ConflictError(msg)
    dependent = db.scalars(
        select(Config.id).where(Config.based_on_config_id == config.id).limit(1)
    ).first()
    if dependent is not None:
        msg = "Other configs are based on this one, so it cannot be deleted"
        raise ConflictError(msg)
    for revision in revisions:
        db.delete(revision)
    db.flush()
    db.delete(config)
    db.commit()


def write_draft(
    db: Session,
    access: Access,
    config: Config,
    changes: list[dict[str, Any]],
    author_kind: AuthorKind,
) -> Config:
    """Apply `changes` to the draft, the last write to a path winning.

    A write drops the entries for its path and the paths below it, then appends.
    """
    policy.require(access, ProjectRole.EDITOR)
    entries = [_entry(c, author_kind, access.user.id) for c in changes]
    config = _lock(db, access, config)
    draft = list(config.draft or [])
    for entry in entries:
        path = entry["path"]
        draft = [
            e
            for e in draft
            if e["path"] != path and not e["path"].startswith(f"{path}.")
        ]
        draft.append(entry)
    _store_draft(db, config, draft)
    return config


def replace_draft(
    db: Session,
    access: Access,
    config: Config,
    entries: list[dict[str, Any]],
    author_kind: AuthorKind,
) -> Config:
    """Replace the whole draft with `entries`, in order."""
    policy.require(access, ProjectRole.EDITOR)
    stamped = [_entry(c, author_kind, access.user.id) for c in entries]
    config = _lock(db, access, config)
    _store_draft(db, config, stamped)
    return config


def _store_draft(db: Session, config: Config, draft: list[dict[str, Any]]) -> None:
    config.draft = draft
    config.draft_version = (config.draft_version or 0) + 1
    config.updated_at = utcnow()
    db.commit()
    jobs_nudge.current().publish_config_draft(config.id)


def _base_revision_id(db: Session, config: Config) -> uuid.UUID | None:
    if config.based_on_config_id is None:
        return None
    base = _newest(db, config.based_on_config_id)
    if base is None:
        msg = "The config this one is based on has no saved version"
        raise UnprocessableError(msg)
    return base.id


def _cut(
    db: Session,
    access: Access,
    config: Config,
    note: str | None,
    author_kind: str,
) -> ConfigRevision:
    sha = access.project.workflow_sha
    if sha is None:
        raise WorkflowNotReadyError
    number = (
        db.scalar(
            select(func.max(ConfigRevision.number)).where(
                ConfigRevision.config_id == config.id
            )
        )
        or 0
    ) + 1
    revision = ConfigRevision(
        config_id=config.id,
        number=number,
        change_set=copy.deepcopy(config.draft or []),
        note=note,
        base_revision_id=_base_revision_id(db, config),
        workflow_sha=sha,
        created_by=access.user.id,
        created_by_kind=author_kind,
    )
    db.add(revision)
    db.commit()
    return revision


def cut_revision(
    db: Session,
    access: Access,
    config: Config,
    note: str | None,
    author_kind: AuthorKind,
) -> ConfigRevision:
    """Freeze the draft as the next revision, against the base's newest revision and
    the project's workflow sha."""
    policy.require(access, ProjectRole.EDITOR)
    config = _lock(db, access, config)
    return _cut(db, access, config, note, author_kind)


def _same_change_set(a: list[dict[str, Any]], b: list[dict[str, Any]]) -> bool:
    def core(entries: list[dict[str, Any]]) -> list[tuple[Any, Any, Any]]:
        return [(e["path"], e["op"], e.get("value")) for e in entries]

    # JSON keeps bool, int and float apart; plain == treats True, 1 and 1.0 as equal.
    return json.dumps(core(a), sort_keys=True) == json.dumps(core(b), sort_keys=True)


def revision_for_run(
    db: Session, access: Access, config: Config, author_kind: AuthorKind
) -> ConfigRevision:
    """The newest revision when it matches the draft, base revision and sha, else a
    new one."""
    policy.require(access, ProjectRole.EDITOR)
    config = _lock(db, access, config)
    newest = _newest(db, config.id)
    if (
        newest is not None
        and newest.workflow_sha == access.project.workflow_sha
        and newest.base_revision_id == _base_revision_id(db, config)
        and _same_change_set(newest.change_set, config.draft or [])
    ):
        db.rollback()  # releases the row lock
        return newest
    return _cut(db, access, config, None, author_kind)


def list_revisions(db: Session, access: Access, config: Config) -> list[ConfigRevision]:
    """The config's revisions, oldest first."""
    policy.require(access, ProjectRole.VIEWER)
    _owned(access, config)
    return list(
        db.scalars(
            select(ConfigRevision)
            .where(ConfigRevision.config_id == config.id)
            .order_by(ConfigRevision.number)
        )
    )


def get_revision(
    db: Session, access: Access, config: Config, number: int
) -> tuple[ConfigRevision, Resolution]:
    """Revision `number` with its resolved values."""
    policy.require(access, ProjectRole.VIEWER)
    _owned(access, config)
    revision = db.scalars(
        select(ConfigRevision).where(
            ConfigRevision.config_id == config.id, ConfigRevision.number == number
        )
    ).first()
    if revision is None:
        msg = "This config has no such version"
        raise NotFoundError(msg)
    return revision, resolve_revision(db, revision)
