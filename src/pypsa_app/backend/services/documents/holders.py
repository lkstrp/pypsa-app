"""Who points at a document. Each holder contributes its own lookup."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from pypsa_app.backend.services.boards.placed import check_placed
from pypsa_app.backend.services.boards.rows import release_document
from pypsa_app.backend.services.boards.uses import board_uses

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable

    from pydantic import BaseModel
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.documents import DocumentUse
    from pypsa_app.backend.services.access.policy import Access

__all__ = ["HOLDERS", "Holder"]


@dataclass(frozen=True)
class Holder:
    """One kind of pointer to a document.

    `uses` takes the document's address and lists where it is used. `check` refuses
    a new body the places showing the document would not take. `release` runs
    before the document is deleted and detaches the rows that outlive it. The others
    go with the document through a cascading foreign key.
    """

    name: str
    uses: Callable[[Session, Project, str], list[DocumentUse]]
    check: Callable[[Session, Access, uuid.UUID, BaseModel], None]
    release: Callable[[Session, uuid.UUID], None]


HOLDERS: tuple[Holder, ...] = (
    Holder("board", board_uses, check_placed, release_document),
)
