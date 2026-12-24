"""Who points at a document, and what a write or a delete owes them."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from pypsa_app.backend.services.boards.placed import check_placed
from pypsa_app.backend.services.boards.rows import release_document

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable

    from pydantic import BaseModel
    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.access.policy import Access

__all__ = ["HOLDERS", "Holder"]


@dataclass(frozen=True)
class Holder:
    """One kind of pointer to a document.

    `check` refuses a new body the places showing the document would not take.
    `release` runs before the document is deleted and settles the rows pointing to
    it that the foreign key alone would not leave right.
    """

    name: str
    check: Callable[[Session, Access, uuid.UUID, BaseModel], None]
    release: Callable[[Session, uuid.UUID], None]


HOLDERS: tuple[Holder, ...] = (Holder("board", check_placed, release_document),)
