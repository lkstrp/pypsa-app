"""Report documents: slugs, text edits and what the markdown refers to."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, TypedDict

from sqlalchemy import select

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.models import Document, ProjectRole
from pypsa_app.backend.schemas.chart_inputs import normalized_path
from pypsa_app.backend.schemas.directive import (
    cited_address,
    directive_networks,
    fenced_spans,
    parse_chart_directives,
    parse_entity_ref_offsets,
    parse_leaf_lines,
)
from pypsa_app.backend.schemas.documents import ReportBody
from pypsa_app.backend.schemas.limits import DOCUMENT_TEXT_MAX
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.documents import responses, store
from pypsa_app.backend.services.documents.citations import (
    cited_charts,
    cited_tables,
    settle,
)
from pypsa_app.backend.utils.text_edit import Ambiguous, NotFound, replace_once

if TYPE_CHECKING:
    import uuid
    from collections.abc import Mapping

    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.address import Address
    from pypsa_app.backend.schemas.documents import DocumentResponse
    from pypsa_app.backend.services.access.policy import Access
    from pypsa_app.backend.services.documents.citations import CitedChart

__all__ = [
    "ReportCandidate",
    "ReportNotFoundError",
    "candidate_listing",
    "candidates",
    "edit_text",
    "first_heading",
    "network_paths",
    "resolve_slug",
]


class ReportCandidate(TypedDict):
    slug: str
    name: str


def candidate_listing(found: list[ReportCandidate]) -> str:
    """Return the candidates as ``slug (name), ...``, ``none`` when empty."""
    return ", ".join(f"{c['slug']} ({c['name']})" for c in found) or "none"


class ReportNotFoundError(NotFoundError):
    """No report of the project has the slug, carrying the project's reports."""

    def __init__(self, slug: str, found: list[ReportCandidate]) -> None:
        super().__init__(
            f"No report '{slug}' in this project. Reports: {candidate_listing(found)}."
        )
        self.candidates = found

    def extras(self) -> dict[str, Any]:
        return {"candidates": self.candidates}


def candidates(db: Session, access: Access) -> list[ReportCandidate]:
    """Return the project's reports as slug and name, newest first."""
    rows = db.execute(
        select(Document.slug, Document.name)
        .where(Document.project_id == access.project.id, Document.kind == "report")
        .order_by(Document.created_at.desc(), Document.id)
    )
    return [{"slug": slug, "name": name} for slug, name in rows if slug is not None]


def resolve_slug(db: Session, access: Access, slug: str) -> Document:
    """Return the project's report with ``slug``, else `ReportNotFoundError`."""
    document = db.scalars(
        select(Document).where(
            Document.project_id == access.project.id,
            Document.kind == "report",
            Document.slug == slug,
        )
    ).first()
    if document is None:
        raise ReportNotFoundError(slug, candidates(db, access))
    return document


def _chart_paths(
    attrs: Mapping[str, str],
    address: Address | None,
    charts: Mapping[Address, CitedChart],
) -> list[str]:
    if "address" not in attrs:
        return directive_networks(attrs)
    if address is None:
        return []
    if address.kind == "network" and address.item is not None:
        return [normalized_path(address.id)]
    chart = charts.get(address)
    return [] if chart is None else getattr(chart.body.definition, "networks", [])


def network_paths(
    db: Session, project_id: uuid.UUID, markdowns: Mapping[uuid.UUID, str]
) -> dict[uuid.UUID, list[str]]:
    """Per report id, the network paths its markdown draws on, in order of appearance.

    A cited chart or table names the networks of its document at the cited version,
    a `network:` board item its own path, an `inputs:` or `run:` item none. An inline
    `::chart` carries its networks, a malformed one names none. A path whose record
    is gone stays listed, as the reference is the report's own.
    """
    leaves = {
        report_id: [
            (leaf, cited_address(leaf.attrs)) for leaf in parse_chart_directives(body)
        ]
        for report_id, body in markdowns.items()
    }
    charts = cited_charts(
        db,
        project_id,
        (address for found in leaves.values() for _, address in found if address),
    )
    table_leaves = {
        report_id: [
            (leaf.offset, cited_address(leaf.attrs))
            for leaf in parse_leaf_lines(body, "table")
        ]
        for report_id, body in markdowns.items()
    }
    tables = cited_tables(
        db,
        project_id,
        (address for found in table_leaves.values() for _, address in found if address),
    )
    result: dict[uuid.UUID, list[str]] = {}
    for report_id, body in markdowns.items():
        found: list[tuple[int, str]] = [
            (leaf.offset, path)
            for leaf, address in leaves[report_id]
            for path in _chart_paths(leaf.attrs, address, charts)
        ]
        found.extend(
            (offset, path)
            for offset, address in table_leaves[report_id]
            if address in tables
            # A file table reads an input file, not a network.
            for path in getattr(tables[address].body.definition, "networks", [])
        )
        found.extend(
            (offset, ref)
            for offset, (kind, ref) in parse_entity_ref_offsets(body)
            if kind == "network"
        )
        found.sort(key=lambda pair: pair[0])
        result[report_id] = list(dict.fromkeys(path for _, path in found))
    return result


_ATX_HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+([^ \t].*)$")


def _heading_text(line: str) -> str | None:
    """Return the text of an ATX heading line, without its closing `#` run."""
    match = _ATX_HEADING.match(line)
    if match is None:
        return None
    text = match[1].rstrip(" \t")
    # Only a run with a blank before it closes the heading, so `# C#` keeps its `#`.
    unclosed = text.rstrip("#")
    return unclosed.rstrip(" \t") if unclosed.endswith((" ", "\t")) else text


def first_heading(markdown: str) -> str | None:
    """Return the text of the first ATX heading of any level outside a code fence."""
    # Spans and lines both come in document order, so one pass over each is enough.
    spans = iter(fenced_spans(markdown))
    span = next(spans, range(0))
    offset = 0
    for line in markdown.splitlines(keepends=True):
        while span and span.stop <= offset:
            span = next(spans, range(0))
        fenced = offset in span
        offset += len(line)
        if not fenced and (text := _heading_text(line.rstrip("\r\n"))):
            return text
    return None


def _check_length(name: str, value: str) -> None:
    if len(value) > DOCUMENT_TEXT_MAX:
        msg = f"{name} must be 0 to {DOCUMENT_TEXT_MAX} characters, got {len(value)}"
        raise UnprocessableError(msg)


def edit_text(
    db: Session,
    access: Access,
    document_id: uuid.UUID,
    old: str,
    new: str,
    *,
    message_id: uuid.UUID | None = None,
) -> tuple[DocumentResponse, str]:
    """Replace the one occurrence of ``old`` in the current text, under the row lock.

    Returns the report and the text it replaced, read under the lock. ``old`` must
    match once, overlapping matches included.

    No version token: the text is re-read after the lock, so an edit composes with
    whatever was saved in between. An empty ``old`` matches only an empty document
    (the first write of a fresh report).
    """
    require(access, ProjectRole.EDITOR)
    _check_length("old_string", old)
    _check_length("new_string", new)
    store.get(db, access.project.id, document_id, "report")
    store.hold_message(db, message_id)
    document = store.lock(db, document_id)
    version = store.current(db, [document_id])[document_id]
    text = ReportBody.model_validate(version.body).markdown
    body = NotFound() if old == "" and text != "" else replace_once(text, old, new)
    try:
        if isinstance(body, NotFound):
            msg = "old_string not found in the report"
            raise UnprocessableError(msg)  # noqa: TRY301 - one rollback site below
        if isinstance(body, Ambiguous):
            msg = (
                f"old_string is not unique in the report ({body.count} matches), "
                "add more context"
            )
            raise UnprocessableError(msg)  # noqa: TRY301 - one rollback site below
        _check_length("markdown", body)
    except UnprocessableError:
        db.rollback()
        raise
    try:
        settled = settle(
            db,
            access,
            ReportBody(markdown=body),
            previous=ReportBody(markdown=text),
            message_id=message_id,
        )
        saved = version
        if settled.markdown != text:
            saved = store.append(
                db,
                document,
                settled,
                author_id=access.user.id,
                message_id=message_id,
            )
    except Exception:
        db.rollback()
        raise
    db.commit()
    return responses.response(db, access, document, saved), text
