"""The boards service: read a board, place charts on it, remove and restore entries.

Writes need the editor role and touch `board_entries` and the chart documents
its rows point to.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import uuid
from typing import TYPE_CHECKING, Literal, NamedTuple, cast

from sqlalchemy import func, select

from pypsa_app.backend.errors import ConflictError, NotFoundError, UnprocessableError
from pypsa_app.backend.models import BoardEntry, ProjectRole
from pypsa_app.backend.models.boards import EntryOrigin
from pypsa_app.backend.schemas.address import Address
from pypsa_app.backend.schemas.boards import (
    MAX_BOARD_ENTRIES,
    MAX_PLACED,
    AddEntry,
    Board,
    PlaceAddress,
    PlaceDefinition,
    PlacedEntry,
    PlaceEntry,
    RowChange,
)
from pypsa_app.backend.schemas.documents import ChartBody
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.boards.compare import (
    open_run_networks,
    run_members,
    unconverted_networks,
)
from pypsa_app.backend.services.boards.kinds import (
    KINDS,
    open_compare,
    project_run,
)
from pypsa_app.backend.services.boards.merge import (
    catalogue_figure,
    fingerprint,
    hidden_by_default,
    merge,
    missing,
)
from pypsa_app.backend.services.boards.stored import (
    Stored,
    StoredRow,
    read_stored,
)
from pypsa_app.backend.services.charts.bind import bind_all
from pypsa_app.backend.services.charts.registry import title_of
from pypsa_app.backend.services.documents import responses, store
from pypsa_app.backend.services.documents.kinds import NAME_MAX, checked_body
from pypsa_app.backend.services.store.snapshots import lock_project

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Document
    from pypsa_app.backend.schemas.boards import (
        BoardFigure,
        HiddenFigure,
        PlaceItem,
        ScopeKind,
    )
    from pypsa_app.backend.schemas.catalogue import CatalogueEntry
    from pypsa_app.backend.schemas.charts import ChartDefinition
    from pypsa_app.backend.services.access.policy import Access
    from pypsa_app.backend.services.boards.kinds import View
    from pypsa_app.backend.services.charts.recipes import RunSubject

__all__ = [
    "CompareView",
    "PlacedEntry",
    "add_entry",
    "board",
    "compare_view",
    "place_charts",
    "point_entry",
    "remove_entry",
    "reorder",
    "resolve_figure",
    "restore_entry",
]


class _Scope:
    """One board's address, with its catalogue and stored rows."""

    def __init__(
        self,
        db: Session,
        access: Access,
        kind: ScopeKind,
        scope_id: str,
        view: View | None = None,
    ) -> None:
        self.db = db
        self.access = access
        self.project_id = access.project.id
        self.kind = kind
        view = view or KINDS[kind].open(db, access, scope_id)
        self.scope_id = view.scope_id
        self.entries: list[CatalogueEntry] = view.outcomes
        self.name = view.name
        self.own_version = view.own_version
        self.project = access.project
        self.catalogue = {e.slug: e for e in self.entries if e.definition is not None}

    def rows(self) -> list[BoardEntry]:
        return list(
            self.db.scalars(
                select(BoardEntry).where(
                    BoardEntry.project_id == self.project_id,
                    BoardEntry.scope_kind == self.kind,
                    BoardEntry.scope_id == self.scope_id,
                )
            )
        )

    def next_position(self) -> int:
        top = self.db.scalar(
            select(func.max(BoardEntry.position)).where(
                BoardEntry.project_id == self.project_id,
                BoardEntry.scope_kind == self.kind,
                BoardEntry.scope_id == self.scope_id,
            )
        )
        return 0 if top is None else top + 1

    def new_row(self, **fields: object) -> BoardEntry:
        # A slot's row is uncounted, so a full board can still hide a default.
        if fields.get("slug") is None and (
            sum(r.slug is None for r in self.rows()) >= MAX_BOARD_ENTRIES
        ):
            msg = (
                f"A board holds at most {MAX_BOARD_ENTRIES} added figures; "
                "remove one first."
            )
            raise UnprocessableError(msg)
        row = BoardEntry(
            project_id=self.project_id,
            scope_kind=self.kind,
            scope_id=self.scope_id,
            position=self.next_position(),
            **fields,
        )
        self.db.add(row)
        self.db.flush()
        return row

    def stored(self) -> Stored:
        return read_stored(self.db, self.rows())

    def merged(self) -> tuple[list[BoardFigure], list[HiddenFigure]]:
        """Return the board's figures and hidden slots, as `merge` lays them out."""
        return merge(self.entries, self.stored().rows)

    def with_documents(
        self, figures: list[BoardFigure], stored: Stored
    ) -> list[BoardFigure]:
        """Return the figures, each stored one with its document."""
        items = {
            item.id: item
            for item in responses.list_items(
                self.db, self.access, stored.documents, stored.versions
            )
        }
        document_of = {
            (row.slug or str(row.id)): items[row.document]
            for row in stored.rows
            if row.document is not None
        }
        return [
            f.model_copy(update={"document": document_of[f.entry_id]})
            if f.entry_id in document_of
            else f
            for f in figures
        ]

    def version(self, rows: list[StoredRow]) -> str:
        """Return the scope's own version, each document's number and bound version."""
        placed = {str(row.id): row for row in rows if row.definition}
        bounds = bind_all(
            self.db,
            self.project,
            [_defined(row) for row in placed.values()],
        )
        entries = sorted(
            [row_id, row.version, "unbound" if bound is None else bound.version]
            for (row_id, row), bound in zip(placed.items(), bounds, strict=True)
        )
        payload = json.dumps([self.own_version(), entries])
        return hashlib.sha256(payload.encode()).hexdigest()

    def board(self) -> Board:
        stored = self.stored()
        figures, hidden = merge(self.entries, stored.rows)
        skipped = sorted(
            (e for e in self.entries if e.skipped is not None),
            key=lambda e: e.skipped != "UNSOLVED",
        )
        return Board(
            scope_kind=self.kind,
            scope_id=self.scope_id,
            name=self.name,
            version=self.version(stored.rows),
            figures=self.with_documents(figures, stored),
            hidden=hidden,
            skipped=skipped,
            missing=missing(stored.rows),
        )


def board(
    db: Session,
    access: Access,
    kind: ScopeKind,
    scope_id: str,
    *,
    convert: bool = False,
) -> Board:
    """Return the board of a network, a run folder or a run comparison.

    With `convert` a comparison asks for the run's networks that have no record yet.
    """
    if convert and kind == "compare":
        run = project_run(db, access.project, scope_id)
        open_run_networks(db, access.project, run)
    return _Scope(db, access, kind, scope_id).board()


class CompareView(NamedTuple):
    subject: RunSubject
    board: Board
    unconverted: list[str]


def compare_view(db: Session, access: Access, run_id: str) -> CompareView:
    """Return a run's compare members and board, from one walk of its records.

    `unconverted` names the networks that may still join them, without asking for any.
    """
    run = project_run(db, access.project, run_id)
    subject = run_members(db, access.project, run)
    view = open_compare(db, access, run_id, subject)
    return CompareView(
        subject,
        _Scope(db, access, "compare", run_id, view).board(),
        unconverted_networks(db, access.project, run),
    )


def _merged_match(
    scope: _Scope, entry: str
) -> tuple[BoardFigure | None, list[BoardFigure]]:
    """Return the figure an entry id or slug names, and all merged figures."""
    stored = scope.stored()
    merged, _ = merge(scope.entries, stored.rows)
    figures = scope.with_documents(merged, stored)
    found = next((f for f in figures if entry in {f.entry_id, f.slug}), None)
    return found, figures


_LISTED = 20


def resolve_figure(
    db: Session,
    access: Access,
    kind: ScopeKind,
    scope_id: str,
    item: str,
    *,
    draw_hidden: bool = False,
) -> BoardFigure:
    """Return the figure `item` (an entry id or slug) names on a board.

    A skipped or hidden recipe raises `UnprocessableError`, an unknown item
    `NotFoundError` with the entry ids on the board. `draw_hidden` returns a
    hidden recipe instead.
    """
    scope = _Scope(db, access, kind, scope_id)
    found, figures = _merged_match(scope, item)
    if found is not None:
        return found
    entry = next((e for e in scope.entries if e.slug == item), None)
    if entry is None:
        ids = ", ".join(f.entry_id for f in figures[:_LISTED])
        msg = f"Entry {item!r} is not on this board. Entries on it: {ids or 'none'}."
        raise NotFoundError(msg)
    if entry.definition is None:
        msg = f"Figure {item!r} is skipped: {entry.skipped}."
        raise UnprocessableError(msg)
    if draw_hidden:
        return catalogue_figure(entry)
    msg = (
        f"Figure {item!r} is hidden on this board; place it first with "
        f'`place_charts` and {{"entry": "{entry.slug}"}}.'
    )
    raise UnprocessableError(msg)


def _placed(
    scope: _Scope,
    figure: BoardFigure,
    *,
    existing: bool,
    done: _Done | None = None,
) -> PlacedEntry:
    done = done or _Done(None, None)
    if done.document_id is None:
        row = next(
            (r for r in scope.rows() if figure.entry_id in (r.slug, str(r.id))), None
        )
        done = done._replace(document_id=row.document_id if row else None)
    return PlacedEntry(
        entry_id=figure.entry_id,
        title=figure.title,
        gist=figure.gist,
        origin=figure.origin,
        existing=existing,
        document_id=done.document_id,
        document=done.action,
        row=done.row,
    )


def _check_entry(scope: _Scope, index: int, item: PlaceEntry) -> None:
    """Refuse an entry item unless it points at a slot or row `merge` resolves."""
    figures, hidden = scope.merged()
    on_board = {f.entry_id for f in figures} | {h.slug for h in hidden}
    if item.entry in on_board:
        return
    skipped = next(
        (e for e in scope.entries if e.slug == item.entry and e.skipped), None
    )
    if skipped is not None:
        msg = (
            f"Item {index} points at {item.entry!r}, which this board "
            f"does not draw: {skipped.skipped}."
        )
        raise UnprocessableError(msg)
    msg = f"Item {index} points at {item.entry!r}, which is not on the board."
    raise NotFoundError(msg)


_CHART_FORMS = "'chart:<uuid>' or 'chart:<uuid>@<n>'"


def _chart_ref(label: str, text: str) -> tuple[uuid.UUID, int | None]:
    """Return the chart document and pin `text` names, else `UnprocessableError`."""
    if text.startswith("chart:"):
        address = Address.parse(text)
        with contextlib.suppress(ValueError):
            return uuid.UUID(address.id), address.version
    msg = f"{label}: a board places a chart written {_CHART_FORMS}, not {text!r}."
    raise UnprocessableError(msg)


def _lock_charts(scope: _Scope, items: list[PlaceItem]) -> None:
    """Lock the charts the address items name, in id order, before any write."""
    named: dict[uuid.UUID, str] = {}
    for index, item in enumerate(items):
        if isinstance(item, PlaceAddress):
            label = f"Item {index}"
            named.setdefault(_chart_ref(label, item.address)[0], label)
    for document_id, label in sorted(named.items()):
        try:
            store.get(scope.db, scope.project_id, document_id, "chart")
        except NotFoundError:
            msg = f"{label}: no chart 'chart:{document_id}' in this project."
            raise NotFoundError(msg) from None
        store.lock(scope.db, document_id)


def _newest_chart(scope: _Scope, label: str, text: str) -> ChartBody:
    """Return the newest body of the chart `text` names, refusing an outdated pin."""
    document_id, pin = _chart_ref(label, text)
    history = store.versions_of(scope.db, document_id)
    newest = history[0]
    if pin is not None:
        pinned = next((v for v in history if v.number == pin), None)
        if pinned is None:
            msg = f"{label}: {text!r} names no version; the newest is {newest.number}."
            raise NotFoundError(msg)
        if pinned.body != newest.body:
            msg = (
                f"{label}: a board shows the newest version and {text!r} is older; "
                f"place 'chart:{document_id}@{newest.number}'."
            )
            raise UnprocessableError(msg)
    return ChartBody.model_validate(newest.body)


def _validate(scope: _Scope, access: Access, items: list[PlaceItem]) -> None:
    """Pass 1: refuse the whole batch on the first bad item, writing nothing."""
    for index, item in enumerate(items):
        if isinstance(item, PlaceEntry):
            _check_entry(scope, index, item)
            continue
        label = f"Item {index}"
        if isinstance(item, PlaceAddress):
            body = _newest_chart(scope, label, item.address)
            drawn = PlaceDefinition(definition=body.definition, caption=body.caption)
        else:
            drawn = item
        KINDS[scope.kind].check_item(scope, access, label, drawn)


def _hidden_slugs(scope: _Scope) -> set[str]:
    _, hidden = scope.merged()
    return {h.slug for h in hidden}


def _set_shown(scope: _Scope, slug: str, *, shown: bool) -> None:
    """Show or hide the catalogue slot `slug`, dropping any adjustment.

    No row leaves the slot at its default, a row without a document flips it. The
    document an adjustment pointed to stays.
    """
    row = next((r for r in scope.rows() if r.slug == slug), None)
    if shown == (slug not in hidden_by_default(scope.entries)):
        if row is not None:
            scope.db.delete(row)
    elif row is None:
        scope.new_row(slug=slug, origin=EntryOrigin.ADJUSTED, flipped=True)
    else:
        row.document_id = None
        row.flipped = True
    scope.db.flush()


def _show_entry(scope: _Scope, item: PlaceEntry) -> PlacedEntry:
    """Answer with the figure `item` points at, restoring it if it was hidden."""
    if item.entry in _hidden_slugs(scope):
        _set_shown(scope, item.entry, shown=True)
    return _placed(scope, _figure(scope, item.entry), existing=True)


def _place_chart(
    scope: _Scope,
    item: PlaceAddress,
    message_id: uuid.UUID | None,
    *,
    origin: EntryOrigin,
) -> PlacedEntry:
    """Point a new row at the chart, unless a row of the board already shows it."""
    document_id, _ = _chart_ref("The item", item.address)
    row = next((r for r in scope.rows() if r.document_id == document_id), None)
    if row is not None:
        if row.slug is not None and row.slug not in scope.catalogue:
            msg = (
                f"The chart already adjusts {row.slug!r}, which this board does "
                "not draw now."
            )
            raise UnprocessableError(msg)
        return _placed(scope, _figure(scope, row.slug or str(row.id)), existing=True)
    row = scope.new_row(origin=origin, document_id=document_id)
    store.set_listed(scope.db, document_id, message_id=message_id)
    change = RowChange(entry_id=row.id, before=None, after=document_id, made=True)
    figure = _figure(scope, str(row.id))
    done = _Done(document_id, None, change)
    return _placed(scope, figure, existing=False, done=done)


def _place_one(
    scope: _Scope,
    item: PlaceItem,
    message_id: uuid.UUID | None,
    *,
    origin: EntryOrigin,
    title: str | None,
) -> PlacedEntry:
    """Pass 2 for one item, against the board as the earlier items left it."""
    if isinstance(item, PlaceEntry):
        return _show_entry(scope, item)
    if isinstance(item, PlaceAddress):
        return _place_chart(scope, item, message_id, origin=origin)
    key = fingerprint(item.definition)
    figures, hidden = scope.merged()

    for figure in figures:
        if fingerprint(figure.definition) == key:
            return _placed(scope, figure, existing=True)

    for slot in hidden:
        entry = scope.catalogue.get(slot.slug)
        if entry is not None and fingerprint(_drawn(entry)) == key:
            _set_shown(scope, slot.slug, shown=True)
            return _placed(scope, _figure(scope, slot.slug), existing=True)

    body = cast(
        "ChartBody",
        checked_body("chart", {"definition": item.definition, "caption": item.caption}),
    )
    document = _create(scope, title or title_of(item.definition), body, message_id)
    row = scope.new_row(origin=origin, document_id=document.id)
    change = RowChange(entry_id=row.id, before=None, after=document.id, made=True)
    done = _Done(document.id, "created", change)
    return _placed(scope, _figure(scope, str(row.id)), existing=False, done=done)


class _Done(NamedTuple):
    """The document behind a placement, and what it did to it and the board's rows."""

    document_id: uuid.UUID | None
    action: Literal["created"] | None
    row: RowChange | None = None


def _drawn(entry: CatalogueEntry) -> ChartDefinition:
    if entry.definition is None:
        raise AssertionError(entry.slug)
    return entry.definition


def _defined(row: StoredRow) -> ChartDefinition:
    if row.definition is None:
        raise AssertionError(row.id)
    return row.definition


def _figure(scope: _Scope, entry_id: str) -> BoardFigure:
    figures, _ = scope.merged()
    return next(f for f in figures if f.entry_id == entry_id)


def _create(
    scope: _Scope, name: str, body: ChartBody, message_id: uuid.UUID | None
) -> Document:
    """Add a chart document for a placement, without committing."""
    return store.add(
        scope.db,
        scope.project_id,
        "chart",
        name[:NAME_MAX],
        body,
        author_id=scope.access.user.id,
        message_id=message_id,
    )


def place_charts(
    db: Session,
    access: Access,
    kind: ScopeKind,
    scope_id: str,
    items: list[PlaceItem],
    message_id: uuid.UUID | None,
) -> list[PlacedEntry]:
    """Put `items` on the board in order, all or none, and say what each became."""
    require(access, ProjectRole.EDITOR)
    if len(items) > MAX_PLACED:
        msg = f"One placement takes at most {MAX_PLACED} figures."
        raise UnprocessableError(msg)
    scope = _Scope(db, access, kind, scope_id)
    try:
        store.hold_message(db, message_id)
        _lock_charts(scope, items)
        _validate(scope, access, items)
        # Held for the count in `new_row`, and taken before any insert: an insert
        # share-locks the project row, so two adds locking later could deadlock.
        lock_project(db, scope.project_id)
        placed = [
            _place_one(scope, item, message_id, origin=EntryOrigin.ASKED, title=None)
            for item in items
        ]
    except Exception:
        db.rollback()
        raise
    db.commit()
    return placed


def add_entry(
    db: Session, access: Access, kind: ScopeKind, scope_id: str, item: AddEntry
) -> Board:
    """Add the figure or the chart the user chose, then the new board."""
    require(access, ProjectRole.EDITOR)
    scope = _Scope(db, access, kind, scope_id)
    place = (
        PlaceAddress(address=item.address)
        if item.address is not None
        else PlaceDefinition.model_validate(
            {"definition": item.definition, "caption": item.caption}
        )
    )
    try:
        _lock_charts(scope, [place])
        _validate(scope, access, [place])
        lock_project(db, scope.project_id)  # as in `place_charts`
        _place_one(scope, place, None, origin=EntryOrigin.ADDED, title=item.title)
    except Exception:
        db.rollback()
        raise
    db.commit()
    return scope.board()


def reorder(
    db: Session,
    access: Access,
    kind: ScopeKind,
    scope_id: str,
    entry_ids: list[str],
) -> Board:
    """Store the appended entries in `entry_ids` order, then the new board.

    Missing entries need no place in `entry_ids` and stay last.
    """
    require(access, ProjectRole.EDITOR)
    scope = _Scope(db, access, kind, scope_id)
    rows = {str(r.id): r for r in scope.rows()}
    stored = scope.stored().rows
    gone = missing(stored)
    figures, _ = merge(scope.entries, stored)
    appended = {f.entry_id for f in figures if f.slug is None}
    order = [e for e in entry_ids if e not in gone]
    if len(order) != len(set(order)) or set(order) != appended:
        msg = "The order must list every appended entry on the board exactly once."
        raise UnprocessableError(msg)
    for position, entry_id in enumerate([*order, *gone]):
        rows[entry_id].position = position
    db.commit()
    return scope.board()


def remove_entry(
    db: Session, access: Access, kind: ScopeKind, scope_id: str, entry_id: str
) -> Board:
    """Hide a catalogue slot or delete an appended row, then the new board."""
    require(access, ProjectRole.EDITOR)
    scope = _Scope(db, access, kind, scope_id)
    appended = next(
        (r for r in scope.rows() if r.slug is None and str(r.id) == entry_id), None
    )
    if appended is not None:
        db.delete(appended)
    else:
        figures, _ = scope.merged()
        if not any(f.slug == entry_id for f in figures):
            msg = f"No entry {entry_id!r} on this board."
            raise NotFoundError(msg)
        _set_shown(scope, entry_id, shown=False)
    db.commit()
    return scope.board()


def restore_entry(
    db: Session, access: Access, kind: ScopeKind, scope_id: str, slug: str
) -> Board:
    """Un-hide the catalogue slot `slug`, then the new board."""
    require(access, ProjectRole.EDITOR)
    scope = _Scope(db, access, kind, scope_id)
    if slug not in _hidden_slugs(scope):
        msg = f"No hidden entry {slug!r} on this board."
        raise NotFoundError(msg)
    _set_shown(scope, slug, shown=True)
    db.commit()
    return scope.board()


def point_entry(
    db: Session,
    access: Access,
    kind: ScopeKind,
    scope_id: str,
    entry: str,
    document_id: uuid.UUID,
) -> RowChange:
    """Point the board's `entry`, a slot slug or a row id, at a chart document.

    A slot without a row gets one. The chart becomes listed. No commit.
    """
    require(access, ProjectRole.EDITOR)
    scope = _Scope(db, access, kind, scope_id)
    store.get(db, scope.project_id, document_id, "chart")
    store.lock(db, document_id)
    body = _newest_chart(scope, "The chart", f"chart:{document_id}")
    item = PlaceDefinition(definition=body.definition, caption=body.caption)
    label = f"The chart on the {scope.kind} board of {scope.name!r}"
    KINDS[scope.kind].check_item(scope, access, label, item)
    rows = scope.rows()
    if any(r.document_id == document_id for r in rows):
        msg = "The board already shows that chart."
        raise ConflictError(msg)
    if entry in scope.catalogue:
        row = next((r for r in rows if r.slug == entry), None)
    else:
        row = next((r for r in rows if r.slug is None and str(r.id) == entry), None)
        if row is None:
            msg = f"No entry {entry!r} on this board."
            raise NotFoundError(msg)
    if row is None:
        row = scope.new_row(
            slug=entry, origin=EntryOrigin.ADJUSTED, document_id=document_id
        )
        change = RowChange(entry_id=row.id, before=None, after=document_id, made=True)
    else:
        change = RowChange(
            entry_id=row.id,
            before=row.document_id,
            after=document_id,
            made=False,
            origin=row.origin,
        )
        row.document_id = document_id
        row.origin = EntryOrigin.ADJUSTED
        db.flush()
    store.set_listed(db, document_id)
    return change
