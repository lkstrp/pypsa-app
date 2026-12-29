"""Change the chart an address shows, everywhere or in one place."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Literal, NamedTuple, cast

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.schemas.address import Address
from pypsa_app.backend.schemas.directive import recite
from pypsa_app.backend.schemas.documents import ChartBody, ReportBody
from pypsa_app.backend.schemas.pointers import AdjustedChart
from pypsa_app.backend.services import boards
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.documents import service as documents
from pypsa_app.backend.services.documents import store
from pypsa_app.backend.services.documents.kinds import (
    KINDS,
    NAME_MAX,
    checked_body,
    name_after,
)
from pypsa_app.backend.services.documents.report_uses import report_uses
from pypsa_app.backend.services.pointers.resolve import resolve_chart
from pypsa_app.backend.services.pointers.uses import uses_of

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Document
    from pypsa_app.backend.schemas.boards import RowChange
    from pypsa_app.backend.schemas.documents import DocumentUse
    from pypsa_app.backend.schemas.pointers import ResolvedChart
    from pypsa_app.backend.services.access.policy import Access

__all__ = ["adjust_chart"]

# The listed documents an adjustment wrote, for the turn's card.
type _Written = dict[uuid.UUID, Literal["created", "edited"]]


class _Plan(NamedTuple):
    """What an adjustment reads before it writes.

    `scope` is the one place to change, spelled canonically, None for everywhere.
    `shown` is the chart at that place, or for everywhere the board slot of an
    unadjusted recipe. `cites` are the report lines to rewrite, by report, and
    `recaption` says that they lose their own caption.
    """

    chart: ResolvedChart
    scope: Address | None
    shown: ResolvedChart
    uses: list[DocumentUse]
    cites: dict[uuid.UUID, list[str]]
    recaption: bool

    @property
    def written(self) -> set[uuid.UUID]:
        """Return the existing chart and report documents to lock."""
        charts = {self.chart.document_id, self.shown.document_id}
        return {*self.cites, *(c for c in charts if c is not None)}


def adjust_chart(  # noqa: PLR0913 - one keyword per part of the change
    db: Session,
    access: Access,
    address: Address,
    body: ChartBody,
    *,
    scope: Address | None,
    message_id: uuid.UUID | None,
    session_id: uuid.UUID | None,
    recaption: bool = False,
) -> AdjustedChart:
    """Give the chart at `address` the definition `body`, all or nothing.

    Without a `scope` every place following the chart changes. With one, only that
    place changes, and takes a copy of the chart. With `recaption` an adjusted report
    line drops its own caption, which would hide the one of `body`. `uses` leaves out
    the chat `session_id`.
    """
    require(access, ProjectRole.EDITOR)
    KINDS["chart"].check(body)

    def read() -> _Plan:
        return _read(db, access, address, scope, session_id, recaption=recaption)

    try:
        adjusted = _write(db, access, _locked(db, read, message_id), body, message_id)
    except Exception:
        db.rollback()
        raise
    db.commit()
    return adjusted


def _read(
    db: Session,
    access: Access,
    address: Address,
    scope: Address | None,
    session_id: uuid.UUID | None,
    *,
    recaption: bool,
) -> _Plan:
    # A report draws the slot it cites even while the board hides it.
    chart = resolve_chart(db, access, address, draw_hidden=address.kind == "report")
    uses = uses_of(db, access, address, session_id=session_id)
    shown = chart
    cites: dict[uuid.UUID, list[str]] = {}
    if scope is not None:
        scope, shown = _place(db, access, chart, uses, scope)
    elif chart.document_id is None:
        if Address.parse(chart.address).kind == "report":
            # A definition written into the report line, its only place.
            scope = Address.parse(chart.address)
        else:
            shown = resolve_chart(db, access, chart.address, draw_hidden=True)
    _refuse_older_pin(chart, scope, shown)
    place = scope or (Address.parse(chart.place) if chart.place else None)
    recaption = (
        recaption
        and place is not None
        and place.kind == "report"
        and "caption" in (chart if scope is None else shown).frame
    )
    if scope is None:
        # A pinned report line moves to the new version.
        if place is not None and (chart.pinned or recaption):
            cites = _line(place)
    elif scope.kind == "report":
        cites = _line(scope)
    elif scope.kind != "chart":
        # The lines that cite the slot itself, and so would follow the copy.
        for use in report_uses(db, access.project, None, [str(scope)]):
            line = Address.parse(cast("str", use.address))
            for report_id, ids in _line(line).items():
                cites.setdefault(report_id, []).extend(ids)
    return _Plan(chart, scope, shown, uses, cites, recaption)


def _line(place: Address) -> dict[uuid.UUID, list[str]]:
    """Return the report line a report chart place names."""
    return {uuid.UUID(place.id): [cast("str", place.item)]}


def _place(
    db: Session,
    access: Access,
    chart: ResolvedChart,
    uses: list[DocumentUse],
    scope: Address,
) -> tuple[Address, ResolvedChart]:
    """Return the place `scope` names and the chart there, if it shows `chart`.

    A place is a board figure, a report line, or in a chat the pinned address of
    the chart asked for. Anything else is refused with the places.
    """
    places = [u.address for u in uses if u.address is not None]
    if chart.place is not None and chart.place not in places:
        places.append(chart.place)
    if scope.kind == "chart":
        pin = (str(chart.document_id), chart.version)
        if chart.place is None and (scope.id, scope.version) == pin:
            return scope, chart
    else:
        try:
            shown = resolve_chart(db, access, scope, draw_hidden=True)
        except (NotFoundError, UnprocessableError):
            shown = None
        if shown is not None and shown.place in places:
            return Address.parse(shown.place), shown
    if chart.place is None and chart.pinned:
        places.append(chart.address)
    msg = (
        f"Address {str(scope)!r} is not a place showing this chart. The scope is "
        f'"everywhere" or a place that does: {", ".join(places) or "none"}.'
    )
    raise UnprocessableError(msg)


def _refuse_older_pin(
    chart: ResolvedChart, scope: Address | None, shown: ResolvedChart
) -> None:
    """Refuse a change that would cover newer versions of a listed chart.

    Changing only a place pinned at the same version covers none.
    """
    if not (chart.pinned and chart.listed) or chart.version == chart.newest:
        return
    if scope is not None and (
        scope.kind == "chart" or (shown.pinned and shown.version == chart.version)
    ):
        return
    msg = (
        f"{chart.address!r} is an older version of this chart; the newest is "
        f"{chart.newest}. Read 'chart:{chart.document_id}@{chart.newest}' and "
        "change that."
    )
    raise UnprocessableError(msg)


def _locked(
    db: Session, read: Callable[[], _Plan], message_id: uuid.UUID | None
) -> _Plan:
    """Return the plan with every document it writes locked, in id order.

    A lock that finds its document gone rolls back, so all of them come before the
    first write.
    """
    while True:
        plan = read()
        store.hold_message(db, message_id)
        try:
            for document_id in sorted(plan.written):
                store.lock(db, document_id)
        except NotFoundError:
            continue  # rolled back, the next read says what is left
        # Read again, another write may have landed before the locks.
        db.expire_all()
        again = read()
        if again.written <= plan.written:
            return again
        db.rollback()


def _add(
    db: Session,
    access: Access,
    source: ResolvedChart,
    body: ChartBody,
    *,
    written: _Written,
    message_id: uuid.UUID | None,
    listed: bool = True,
) -> Document:
    """Add a chart document holding `body`, named after the chart it stands in for."""
    project_id = access.project.id
    name = source.title
    if source.document_id is None:
        # Unchecked, as a line being repaired may fail the check and this only names it.
        before = ChartBody(definition=source.definition)
    else:
        # The name follows the newest version, which a pin may be behind.
        name = store.get(db, project_id, source.document_id, "chart").name
        newest = store.current(db, [source.document_id])[source.document_id]
        before = ChartBody.model_validate(newest.body)
    document = store.add(
        db,
        project_id,
        "chart",
        name_after("chart", name, before, body)[:NAME_MAX],
        body,
        author_id=access.user.id,
        message_id=message_id,
        listed=listed,
    )
    if listed:
        written[document.id] = "created"
    return document


def _repoint(  # noqa: PLR0913 - one keyword per part of the rewrite
    db: Session,
    access: Access,
    cites: Mapping[uuid.UUID, list[str]],
    address: str | None,
    *,
    written: _Written,
    message_id: uuid.UUID | None,
    frame: Mapping[str, str] | None = None,
    recaption: bool = False,
) -> None:
    """Rewrite the report lines `cites` as `recite` does, a new version of each."""
    for report_id, directive_ids in sorted(cites.items()):
        report = store.get(db, access.project.id, report_id, "report")
        newest = store.current(db, [report_id])[report_id]
        markdown = ReportBody.model_validate(newest.body).markdown
        for directive_id in directive_ids:
            markdown = recite(
                markdown, directive_id, address, frame=frame, recaption=recaption
            )
        body = checked_body("report", {"markdown": markdown})
        documents.write_version(db, access, report, body, message_id=message_id)
        written.setdefault(report_id, "edited")


def _move_off_slot(
    db: Session,
    access: Access,
    plan: _Plan,
    written: _Written,
    message_id: uuid.UUID | None,
) -> None:
    """Make the reports citing the slot cite the chart it shows, which stays."""
    shown = plan.shown
    document_id = shown.document_id
    if document_id is None:
        before = cast(
            "ChartBody",
            checked_body(
                "chart", {"definition": shown.definition, "caption": shown.caption}
            ),
        )
        document_id = _add(
            db, access, shown, before, written=written, message_id=message_id
        ).id
    address = str(Address(surface=f"chart:{document_id}"))
    # A slot shows its own title and gist, which the report keeps showing.
    kept = resolve_chart(db, access, address)
    frame = {}
    if shown.title != kept.title:
        frame["title"] = shown.title
    if shown.caption and shown.caption != kept.caption:
        frame["caption"] = shown.caption
    _repoint(
        db,
        access,
        plan.cites,
        address,
        written=written,
        message_id=message_id,
        frame=frame,
    )


def _change_all(
    db: Session,
    access: Access,
    plan: _Plan,
    body: ChartBody,
    written: _Written,
    message_id: uuid.UUID | None,
) -> tuple[Document, int, list[RowChange]]:
    """Write `body` where every place following the chart reads it."""
    chart = plan.chart
    if chart.document_id is None:
        # An unadjusted recipe gets the document of its slot.
        document = _add(
            db, access, plan.shown, body, written=written, message_id=message_id
        )
        slot = Address.parse(chart.address)
        rows = [boards.point_at(db, access, slot, document.id)]
        if plan.recaption:
            _repoint(
                db,
                access,
                plan.cites,
                None,
                written=written,
                message_id=message_id,
                recaption=True,
            )
        return document, 1, rows
    document = store.get(db, access.project.id, chart.document_id, "chart")
    version = documents.write_version(
        db, access, document, body, message_id=message_id
    ).number
    if chart.listed and version != chart.version:
        written[document.id] = "edited"
    if plan.cites and (plan.recaption or version != chart.version):
        address = str(Address(surface=f"chart:{document.id}", version=version))
        _repoint(
            db,
            access,
            plan.cites,
            address if chart.pinned else None,
            written=written,
            message_id=message_id,
            recaption=plan.recaption,
        )
    return document, version, []


def _change_one(
    db: Session,
    access: Access,
    plan: _Plan,
    scope: Address,
    body: ChartBody,
    written: _Written,
    message_id: uuid.UUID | None,
) -> tuple[Document, int, list[RowChange]]:
    """Give the place `scope` a copy of the chart holding `body`."""
    if scope.kind == "chart":
        document = _add(
            db,
            access,
            plan.shown,
            body,
            written=written,
            message_id=message_id,
            listed=False,
        )
        return document, 1, []
    if scope.kind == "report":
        document = _add(
            db, access, plan.shown, body, written=written, message_id=message_id
        )
        address = Address(
            surface=f"chart:{document.id}", version=1 if plan.shown.pinned else None
        )
        _repoint(
            db,
            access,
            plan.cites,
            str(address),
            written=written,
            message_id=message_id,
            recaption=plan.recaption,
        )
        return document, 1, []
    if plan.cites:
        _move_off_slot(db, access, plan, written, message_id)
    document = _add(
        db, access, plan.shown, body, written=written, message_id=message_id
    )
    return document, 1, [boards.point_at(db, access, scope, document.id)]


def _write(
    db: Session,
    access: Access,
    plan: _Plan,
    body: ChartBody,
    message_id: uuid.UUID | None,
) -> AdjustedChart:
    scope = plan.scope
    written: _Written = {}
    if scope is None:
        document, version, rows = _change_all(
            db, access, plan, body, written, message_id
        )
    else:
        document, version, rows = _change_one(
            db, access, plan, scope, body, written, message_id
        )
    place = plan.chart.place if scope is None else str(scope)
    return AdjustedChart(
        address=str(Address(surface=f"chart:{document.id}", version=version)),
        title=document.name,
        place=place,
        copied=scope is not None,
        uses=[u for u in plan.uses if u.address is None or u.address != place],
        rows=rows,
        documents=written,
    )
