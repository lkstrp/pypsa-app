"""The charts and tables a report cites, and what writing one does to them."""

from __future__ import annotations

import re
import secrets
import uuid
from collections import defaultdict
from typing import TYPE_CHECKING, Any, NamedTuple, cast

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.schemas.address import Address
from pypsa_app.backend.schemas.agent import STAGE_ITEM_PATTERN
from pypsa_app.backend.schemas.directive import (
    citations,
    cite_directive,
    definition_from_attrs,
    frame_attrs,
    set_directive_id,
    table_citations,
)
from pypsa_app.backend.schemas.documents import ChartBody, ReportBody, TableBody
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.boards.merge import fingerprint
from pypsa_app.backend.services.charts.registry import check_definition
from pypsa_app.backend.services.documents import responses, store
from pypsa_app.backend.services.documents.kinds import (
    KINDS,
    NAME_MAX,
    checked_body,
    name_after,
)

if TYPE_CHECKING:
    from collections.abc import Hashable, Iterable, Mapping, Sequence

    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.charts import ChartDefinition
    from pypsa_app.backend.schemas.documents import DocumentKind
    from pypsa_app.backend.services.access.policy import Access

__all__ = ["CitedChart", "CitedTable", "cited_charts", "cited_tables", "settle"]

# The sort of key and its value.
_Key = tuple[str, "Hashable"]

_PLACE_ID = re.compile(STAGE_ITEM_PATTERN)


class CitedChart(NamedTuple):
    """The chart document an address shows, at the version it names."""

    document_id: uuid.UUID
    listed: bool
    body: ChartBody


class CitedTable(NamedTuple):
    """The table document an address shows, at the version it names."""

    document_id: uuid.UUID
    listed: bool
    body: TableBody


def _cited(
    db: Session,
    project_id: uuid.UUID,
    kind: DocumentKind,
    addresses: Iterable[Address],
) -> dict[Address, tuple[uuid.UUID, bool, dict[str, Any]]]:
    """Read the id, `listed` and body behind the `kind` addresses, in one query."""
    wanted: dict[Address, tuple[uuid.UUID, int | None]] = {}
    for address in addresses:
        if address.kind != kind:
            continue
        try:
            wanted[address] = (uuid.UUID(address.id), address.version)
        except ValueError:
            continue
    found = store.versions_at(db, project_id, kind, set(wanted.values()))
    return {
        address: (key[0], *found[key])
        for address, key in wanted.items()
        if key in found
    }


def cited_charts(
    db: Session, project_id: uuid.UUID, addresses: Iterable[Address]
) -> dict[Address, CitedChart]:
    """Read the project's charts behind `chart:` addresses, in one query."""
    return {
        address: CitedChart(document_id, listed, ChartBody(**body))
        for address, (document_id, listed, body) in _cited(
            db, project_id, "chart", addresses
        ).items()
    }


def cited_tables(
    db: Session, project_id: uuid.UUID, addresses: Iterable[Address]
) -> dict[Address, CitedTable]:
    """Read the project's tables behind `table:` addresses, in one query."""
    return {
        address: CitedTable(document_id, listed, TableBody(**body))
        for address, (document_id, listed, body) in _cited(
            db, project_id, "table", addresses
        ).items()
    }


class _Chart(NamedTuple):
    """One `::chart` line with what it cites or the valid definition it carries."""

    number: int
    attrs: dict[str, str]
    address: Address | None
    definition: ChartDefinition | None


def _inline(attrs: Mapping[str, str]) -> ChartDefinition | None:
    """Return the definition an inline directive carries, None when it is invalid."""
    try:
        definition, _ = definition_from_attrs(attrs)
        check_definition(definition)
    except UnprocessableError:
        return None
    return definition


def _read(markdown: str) -> list[_Chart]:
    return [
        _Chart(
            number=c.line - 1,
            attrs=c.attrs,
            address=c.address,
            definition=None if "address" in c.attrs else _inline(c.attrs),
        )
        for c in citations(markdown)
    ]


def _keys(chart: _Chart, cited: Mapping[Address, CitedChart]) -> list[_Key]:
    """Return what a line is recognised by when it comes back without its id.

    A line asks by the first key and answers to all of them.
    """
    if chart.definition is not None:
        return [("chart", fingerprint(chart.definition))]
    if "address" not in chart.attrs:
        attrs = frozenset((k, v) for k, v in chart.attrs.items() if k != "id")
        return [("line", attrs)]
    keys: list[_Key] = [("address", chart.attrs["address"])]
    if chart.address is not None and (found := cited.get(chart.address)):
        keys.append(("chart", fingerprint(found.body.definition)))
    return keys


def _authored_ids(charts: Sequence[_Chart]) -> list[str | None]:
    """Return each line's own id, None where it is unusable or taken above."""
    ids: list[str | None] = []
    for chart in charts:
        own = chart.attrs.get("id", "")
        ids.append(own if _PLACE_ID.match(own) and own not in ids else None)
    return ids


def _assign_ids(
    charts: Sequence[_Chart],
    before: Sequence[_Chart],
    cited: Mapping[Address, CitedChart],
) -> list[str]:
    """Keep the ids the lines carry and give the others their previous or a new one."""
    ids = _authored_ids(charts)
    taken = set(filter(None, ids))
    free = [
        (old_id, _keys(old, cited))
        for old in before
        if _PLACE_ID.match(old_id := old.attrs.get("id", ""))
    ]
    assigned = []
    for chart, own in zip(charts, ids, strict=True):
        place = own
        if place is None:
            key = _keys(chart, cited)[0]
            place = next(
                (i for i, keys in free if i not in taken and key in keys), None
            )
        while place is None or (own is None and place in taken):
            place = secrets.token_hex(4)
        taken.add(place)
        assigned.append(place)
    return assigned


def _add_chart(
    db: Session,
    access: Access,
    definition: ChartDefinition,
    frame: Mapping[str, str],
    message_id: uuid.UUID | None,
) -> str:
    """Add a listed chart document for an inline definition and return its address."""
    body = checked_body(
        "chart", {"definition": definition, "caption": frame.get("caption")}
    )
    name = frame.get("title", "").strip()[:NAME_MAX]
    document = store.add(
        db,
        access.project.id,
        "chart",
        name or str(KINDS["chart"].derived_name(body)),
        body,
        author_id=access.user.id,
        message_id=message_id,
    )
    return responses.address_of("chart", document.id)


def _keeps_frame(
    db: Session, project_id: uuid.UUID, address: str, frame: Mapping[str, str]
) -> bool:
    """Return whether an inline line citing `address` keeps its title and caption.

    What the line leaves out, the cited chart must not add.
    """
    if "title" in frame and "caption" in frame:
        return True
    parsed = Address.parse(address)
    cited = cited_charts(db, project_id, [parsed])[parsed]
    if "caption" not in frame and cited.body.caption:
        return False
    if "title" in frame:
        return True
    name = store.get(db, project_id, cited.document_id).name
    newest = store.current(db, [cited.document_id])[cited.document_id]
    shown = name_after("chart", name, ChartBody.model_validate(newest.body), cited.body)
    return shown == KINDS["chart"].derived_name(cited.body)


def settle(
    db: Session,
    access: Access,
    body: ReportBody,
    *,
    previous: ReportBody | None,
    message_id: uuid.UUID | None,
) -> ReportBody:
    """Return the body to store for a report write. No commit.

    Every `::chart` line gets an id that is unique in the report, and a valid inline
    definition becomes a citation of a chart document. An equal definition cited by
    `previous` or further up cites that document again, so text sent twice adds none,
    unless that would show a title or caption the line does not have.
    Cited charts and tables become listed. What cannot be read stays as written,
    apart from its id.
    """
    require(access, ProjectRole.EDITOR)
    charts = _read(body.markdown)
    before = [] if previous is None else _read(previous.markdown)
    cited = cited_charts(
        db, access.project.id, (c.address for c in before + charts if c.address)
    )
    # fingerprint of a chart to the addresses that cite it
    known: defaultdict[_Key, list[str]] = defaultdict(list)
    for old in before:
        for key in _keys(old, cited):
            if key[0] == "chart" and old.address:
                known[key].append(old.attrs["address"])

    try:
        lines = body.markdown.split("\n")
        shown: list[Address] = []
        for chart, place in zip(
            charts, _assign_ids(charts, before, cited), strict=True
        ):
            line = lines[chart.number]
            keys = _keys(chart, cited)
            if chart.definition is None:
                if chart.address in cited:
                    known[keys[-1]].append(chart.attrs["address"])
                    shown.append(chart.address)
                if chart.attrs.get("id") != place:
                    lines[chart.number] = set_directive_id(line, place)
                continue
            frame = frame_attrs(chart.attrs)
            address = next(
                (
                    a
                    for a in dict.fromkeys(known[keys[0]])
                    if _keeps_frame(db, access.project.id, a, frame)
                ),
                None,
            )
            if address is None:
                address = _add_chart(db, access, chart.definition, frame, message_id)
                known[keys[0]].append(address)
            else:
                shown.append(Address.parse(address))
            ending = "\r" if line.endswith("\r") else ""
            lines[chart.number] = cite_directive(address, place, frame) + ending

        tables = cited_tables(db, access.project.id, table_citations(body.markdown))
        found = [*(cited[a] for a in shown if a in cited), *tables.values()]
        # sorted, so two writes take the row locks in one order
        for document_id in sorted({c.document_id for c in found if not c.listed}):
            store.set_listed(db, document_id, message_id=message_id)
        settled = checked_body("report", {"markdown": "\n".join(lines)})
    except UnprocessableError:
        db.rollback()
        raise
    return cast("ReportBody", settled)
