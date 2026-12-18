"""The map document: its row, its lock and its responses."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import select, update
from sqlalchemy.orm import joinedload

from pypsa_app.backend.errors import ConflictError, ErrorCode, NotFoundError
from pypsa_app.backend.models import (
    MapDocument,
    Project,
    ProjectRole,
    stamp_matches,
    utcnow,
)
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.maps import MapListItem, MapResponse, MapSpec
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.maps.layers import validate_spec

if TYPE_CHECKING:
    import uuid
    from datetime import datetime

    from sqlalchemy.engine import CursorResult
    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.access.policy import Access

logger = logging.getLogger(__name__)

EMPTY_SPEC = MapSpec(version=1)


class MapConflictError(ConflictError):
    """The map changed since the caller opened it; carries the current map."""

    code = ErrorCode.MAP_CONFLICT

    def __init__(self, current: MapResponse) -> None:
        super().__init__("The map changed since you opened it.")
        self.current = current

    def extras(self) -> dict[str, Any]:
        return {"map": self.current.model_dump(mode="json")}


def _dump(spec: MapSpec) -> dict[str, Any]:
    return spec.model_dump(mode="json")


def map_response(document: MapDocument) -> MapResponse:
    return MapResponse(
        id=document.id,
        project_id=document.project_id,
        name=document.name,
        spec=MapSpec.model_validate(document.spec),
        created_at=document.created_at,
        updated_at=document.updated_at,
    )


def map_list_item(document: MapDocument) -> MapListItem:
    return MapListItem(
        id=document.id,
        project_id=document.project_id,
        name=document.name,
        layer_count=len(document.spec.get("layers", [])),
        updated_at=document.updated_at,
    )


def is_current(document: MapDocument, token: datetime) -> bool:
    """Whether a client-echoed ``updated_at`` matches the map's."""
    return stamp_matches(document.updated_at, token)


def load_map(db: Session, map_id: uuid.UUID) -> MapDocument | None:
    """Return a map with its project's membership rows."""
    return (
        db.scalars(
            select(MapDocument)
            .options(joinedload(MapDocument.project).selectinload(Project.members))
            .where(MapDocument.id == map_id)
        )
        .unique()
        .first()
    )


def list_maps(db: Session, access: Access) -> list[MapListItem]:
    """Return the project's maps, newest first."""
    require(access, ProjectRole.VIEWER)
    rows = db.scalars(
        select(MapDocument)
        .where(MapDocument.project_id == access.project.id)
        .order_by(MapDocument.updated_at.desc(), MapDocument.created_at.desc())
    ).all()
    return [map_list_item(r) for r in rows]


def create_map(
    db: Session, access: Access, name: str, spec: MapSpec | None
) -> MapResponse:
    require(access, ProjectRole.EDITOR)
    spec = spec or EMPTY_SPEC
    validate_spec(spec)
    document = MapDocument(project_id=access.project.id, name=name, spec=_dump(spec))
    db.add(document)
    db.commit()
    db.refresh(document)
    logger.info(
        "Map created",
        extra={"map_id": str(document.id), "created_by": access.user.username},
    )
    return map_response(document)


def _lock(db: Session, map_id: uuid.UUID) -> bool:
    """Take the row's write lock with a no-op update, False when it is gone."""
    return bool(
        cast(
            "CursorResult[Any]",
            db.execute(
                update(MapDocument)
                .where(MapDocument.id == map_id)
                .values(updated_at=MapDocument.updated_at)
            ),
        ).rowcount
    )


def lock_and_refresh(db: Session, document: MapDocument) -> MapDocument:
    """Lock and refresh the row, `NotFoundError` when it is gone."""
    if not _lock(db, document.id):
        db.rollback()
        msg = "Map not found"
        raise NotFoundError(msg)
    db.refresh(document)
    return document


def save_map(
    db: Session,
    access: Access,
    document: MapDocument,
    *,
    expected: datetime | None,
    name: str | None,
    spec: MapSpec | None,
) -> MapResponse:
    """Whole-document save behind the ``updated_at`` token, checked under the lock.

    A missing or stale ``expected`` raises `MapConflictError` with the current
    map and nothing written.
    """
    require(access, ProjectRole.EDITOR)
    if spec is not None:
        validate_spec(spec)
    locked = lock_and_refresh(db, document)
    if expected is None or not is_current(locked, expected):
        current = MapConflictError(map_response(locked))
        # End the transaction so the lock does not outlive the refusal.
        db.rollback()
        raise current
    if name is not None:
        locked.name = name
    if spec is not None:
        locked.spec = _dump(spec)
    locked.updated_at = utcnow()
    # Built under the lock: a refresh after the commit could return another
    # editor's revision, and the client would adopt its token.
    saved = map_response(locked)
    db.commit()
    return saved


def duplicate_map(db: Session, access: Access, document: MapDocument) -> MapResponse:
    require(access, ProjectRole.EDITOR)
    copy = MapDocument(
        project_id=document.project_id,
        name=f"{document.name} copy"[:255],
        spec=document.spec,
    )
    db.add(copy)
    db.commit()
    db.refresh(copy)
    return map_response(copy)


def delete_map(db: Session, access: Access, document: MapDocument) -> MessageResponse:
    require(access, ProjectRole.EDITOR)
    _lock(db, document.id)
    db.delete(document)
    db.commit()
    return MessageResponse(message="Map deleted")
