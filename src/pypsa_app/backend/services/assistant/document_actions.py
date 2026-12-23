"""What a turn's document tools do: services over the turn's ``Access``.

Each save carries the turn's assistant message, so undo and the change card find it.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.schemas.address import Address
from pypsa_app.backend.schemas.documents import ReportDocumentResponse
from pypsa_app.backend.services.assistant.results import (
    AgentDocument,
    AgentDocumentList,
    AgentDocumentListItem,
)
from pypsa_app.backend.services.documents import reports, service, store

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.documents import DocumentKind
    from pypsa_app.backend.services.access.policy import Access

__all__ = [
    "NoReportTargetError",
    "create_report_action",
    "edit_report_action",
    "list_documents_action",
    "read_document_action",
    "save_document_action",
    "target_report",
]

logger = logging.getLogger(__name__)


class NoReportTargetError(UnprocessableError):
    """No document named and no report focused, carrying the project's reports."""

    def __init__(self, candidates: list[reports.ReportCandidate]) -> None:
        listing = reports.candidate_listing(candidates)
        super().__init__(
            f"No report is focused (reports: {listing}); "
            "name one as 'report:<slug>' in a document argument or the bare slug "
            "in a report argument, or ask the user which report."
        )
        self.candidates = candidates

    def extras(self) -> dict[str, Any]:
        return {"candidates": self.candidates}


def _focused_id(db: Session, access: Access, focused: uuid.UUID | None) -> uuid.UUID:
    """Return the focused report's id; one gone from the project counts as none."""
    if focused is not None:
        try:
            found = service.read(db, access, focused)
        except NotFoundError:
            found = None
        if found is not None and found.kind == "report":
            return found.id
    raise NoReportTargetError(reports.candidates(db, access))


def target_report(
    db: Session, access: Access, slug: str | None, focused: uuid.UUID | None
) -> ReportDocumentResponse:
    """Return the report a tool call addresses: the named slug, else the focused one."""
    if slug is not None:
        target = reports.resolve_slug(db, access, slug).id
    else:
        target = _focused_id(db, access, focused)
    found = service.read(db, access, target)
    assert isinstance(found, ReportDocumentResponse)  # noqa: S101 - resolved as a report
    return found


def _address(
    db: Session, access: Access, document: str | None, focused: uuid.UUID | None
) -> Address:
    if document is not None:
        return Address.parse(document)
    return Address(surface=f"report:{_focused_id(db, access, focused)}")


def list_documents_action(
    db: Session, access: Access, kind: DocumentKind
) -> AgentDocumentList:
    """Return the project's listed documents of ``kind``, newest first."""
    listed = service.list_documents(db, access, kind)
    headings: dict[uuid.UUID, str | None] = {}
    if kind == "report":
        current = store.current(db, [d.id for d in listed])
        headings = {
            d.id: reports.first_heading(str(current[d.id].body.get("markdown", "")))
            for d in listed
        }
    return AgentDocumentList(
        documents=[
            AgentDocumentListItem(
                address=d.address,
                kind=d.kind,
                name=d.name,
                slug=d.slug,
                version=d.version.number,
                updated_at=d.updated_at,
                heading=headings.get(d.id),
            )
            for d in listed
        ]
    )


def read_document_action(
    db: Session, access: Access, document: str | None, focused: uuid.UUID | None
) -> AgentDocument:
    """Return a document at the version its address names, else the newest."""
    address = _address(db, access, document, focused)
    return AgentDocument.from_response(service.resolve(db, access, address))


def save_document_action(
    db: Session,
    access: Access,
    document: str | None,
    focused: uuid.UUID | None,
    *,
    version: int,
    body: dict[str, Any],
    message_id: uuid.UUID,
) -> AgentDocument:
    """Save ``body`` as the document's next version, made from ``version``."""
    address = _address(db, access, document, focused)
    if address.version is not None:
        msg = (
            f"{str(address)!r} names an old version; save to "
            f"'{address.surface}' with the version you read."
        )
        raise UnprocessableError(msg)
    target = service.resolve(db, access, address)
    saved = service.save(
        db,
        access,
        target.id,
        version=version,
        body=body,
        message_id=message_id,
    )
    logger.info(
        "Agent document saved",
        extra={"document_id": str(saved.id), "created_by": access.user.username},
    )
    return AgentDocument.from_response(saved)


def create_report_action(
    db: Session, access: Access, name: str, message_id: uuid.UUID
) -> AgentDocument:
    """Create an empty report."""
    created = service.create(db, access, "report", name, None, message_id=message_id)
    return AgentDocument.from_response(created)


def edit_report_action(
    db: Session,
    access: Access,
    slug: str | None,
    focused: uuid.UUID | None,
    old: str,
    new: str,
    message_id: uuid.UUID,
) -> tuple[AgentDocument, bool]:
    """Replace one unique snippet of the addressed report, no version needed.

    Returns the report and whether the edit changed it.
    """
    target = target_report(db, access, slug, focused).id
    edited, previous = reports.edit_text(
        db, access, target, old, new, message_id=message_id
    )
    logger.info(
        "Agent report edited",
        extra={"document_id": str(edited.id), "created_by": access.user.username},
    )
    agent = AgentDocument.from_response(edited)
    return agent, agent.body["markdown"] != previous
