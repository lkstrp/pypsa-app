"""The config API's read side: each function does one service call and shapes its
result for the wire, naming authors and bases."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from pypsa_app.backend.models import Config, ConfigRevision, User
from pypsa_app.backend.schemas.config import (
    ChangeEntry,
    ConfigBase,
    ConfigDetail,
    ConfigListResponse,
    ConfigSummary,
    DraftChange,
    RevisionDetail,
    RevisionListResponse,
    RevisionSummary,
)
from pypsa_app.backend.services.configs import service

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.access.policy import Access


def _names(
    db: Session, entries: list[dict[str, Any]], *ids: uuid.UUID | None
) -> dict[uuid.UUID | None, str]:
    wanted = {i for i in ids if i}
    wanted |= {uuid.UUID(e["author_id"]) for e in entries if e.get("author_id")}
    if not wanted:
        return {}
    rows = db.execute(select(User.id, User.username).where(User.id.in_(wanted)))
    return {row.id: row.username for row in rows}


def _change_set(
    entries: list[dict[str, Any]], names: dict[uuid.UUID | None, str]
) -> list[ChangeEntry]:
    out = []
    for entry in entries:
        author = uuid.UUID(entry["author_id"]) if entry.get("author_id") else None
        out.append(
            ChangeEntry(
                path=entry["path"],
                op=entry["op"],
                value=entry.get("value"),
                author_kind=entry["author_kind"],
                author_id=author,
                author_name=names.get(author),
                written_at=entry.get("written_at"),
            )
        )
    return out


def _base(config: Config, base_name: str | None) -> ConfigBase:
    if config.based_on_config_id is None:
        return ConfigBase(kind="workflow")
    return ConfigBase(
        kind="config", config_id=config.based_on_config_id, name=base_name
    )


def list_summaries(db: Session, access: Access) -> ConfigListResponse:
    """The project's configs with their bases and newest revision numbers."""
    configs = service.list_configs(db, access)
    by_id: dict[uuid.UUID | None, str] = {c.id: c.name for c in configs}
    newest = service.newest_numbers(db, [c.id for c in configs])
    return ConfigListResponse(
        data=[
            ConfigSummary(
                id=c.id,
                name=c.name,
                base=_base(c, by_id.get(c.based_on_config_id)),
                draft_version=c.draft_version,
                newest_revision=newest.get(c.id),
                created_at=c.created_at,
                updated_at=c.updated_at,
            )
            for c in configs
        ]
    )


def detail(db: Session, access: Access, config: Config) -> ConfigDetail:
    """The config with its change set, authors and resolved values."""
    view = service.get_config(db, access, config)
    config = view.config
    return ConfigDetail(
        id=config.id,
        name=config.name,
        base=_base(config, view.base_name),
        draft_version=config.draft_version,
        newest_revision=view.newest_revision,
        created_at=config.created_at,
        updated_at=config.updated_at,
        change_set=_change_set(config.draft, _names(db, config.draft)),
        resolved=view.resolution.resolved if view.resolution else None,
    )


def create(
    db: Session, access: Access, name: str, based_on: str | None
) -> ConfigDetail:
    """Create a config and return its detail."""
    config = service.create_config(db, access, name, based_on)
    return detail(db, access, config)


def rename(db: Session, access: Access, config: Config, name: str) -> ConfigDetail:
    """Rename the config and return its detail."""
    config = service.rename_config(db, access, config, name)
    return detail(db, access, config)


def write_draft(
    db: Session, access: Access, config: Config, changes: list[DraftChange]
) -> ConfigDetail:
    """Apply a user's draft changes and return the detail. An unset change carries
    no value, so unset fields are dropped before the service sees them."""
    entries = [c.model_dump(exclude_unset=True) for c in changes]
    config = service.write_draft(db, access, config, entries, "user")
    return detail(db, access, config)


def save_version(
    db: Session, access: Access, config: Config, note: str | None
) -> RevisionSummary:
    """Cut the draft as a user's next revision and return its summary."""
    revision = service.cut_revision(db, access, config, note, "user")
    return revision_summary_of(db, revision)


def _revision_summary(
    revision: ConfigRevision, names: dict[uuid.UUID | None, str]
) -> RevisionSummary:
    return RevisionSummary(
        number=revision.number,
        note=revision.note,
        workflow_sha=revision.workflow_sha,
        author_kind=revision.created_by_kind,
        author_id=revision.created_by,
        author_name=names.get(revision.created_by),
        created_at=revision.created_at,
    )


def revision_summary_of(db: Session, revision: ConfigRevision) -> RevisionSummary:
    return _revision_summary(revision, _names(db, [], revision.created_by))


def revision_summaries(
    db: Session, access: Access, config: Config
) -> RevisionListResponse:
    revisions = service.list_revisions(db, access, config)
    names = _names(db, [], *(r.created_by for r in revisions))
    return RevisionListResponse(data=[_revision_summary(r, names) for r in revisions])


def revision_detail(
    db: Session, access: Access, config: Config, number: int
) -> RevisionDetail:
    revision, resolution = service.get_revision(db, access, config, number)
    names = _names(db, revision.change_set, revision.created_by)
    base = (
        db.get(ConfigRevision, revision.base_revision_id)
        if revision.base_revision_id
        else None
    )
    return RevisionDetail(
        **_revision_summary(revision, names).model_dump(),
        change_set=_change_set(revision.change_set, names),
        base_revision=base.number if base else None,
        resolved=resolution.resolved,
    )
