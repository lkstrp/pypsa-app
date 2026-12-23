"""The boards service: read a board, place charts on it, remove and restore entries.

Writes need the editor role and touch `board_entries` and the chart documents
its rows point to.
"""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Literal, NamedTuple

from sqlalchemy import func, select

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.models import BoardEntry, ProjectRole
from pypsa_app.backend.models.boards import EntryOrigin
from pypsa_app.backend.schemas.boards import (
    AddEntry,
    Board,
    PlaceDefinition,
    PlacedEntry,
    PlaceEntry,
)
from pypsa_app.backend.schemas.documents import ChartBody
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.boards.compare import run_members
from pypsa_app.backend.services.boards.kinds import (
    KINDS,
    open_compare,
    project_run,
)
from pypsa_app.backend.services.boards.merge import (
    fingerprint,
    hidden_by_default,
    merge,
)
from pypsa_app.backend.services.boards.stored import (
    Stored,
    StoredRow,
    read_stored,
)
from pypsa_app.backend.services.charts.bind import bind_all
from pypsa_app.backend.services.charts.registry import title_of
from pypsa_app.backend.services.documents import responses, store
from pypsa_app.backend.services.documents.kinds import KINDS as DOCUMENT_KINDS
from pypsa_app.backend.services.documents.kinds import NAME_MAX, name_after

if TYPE_CHECKING:
    import uuid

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
    from pypsa_app.backend.services.charts.recipes import ComparedMember

__all__ = [
    "CompareView",
    "PlacedEntry",
    "add_entry",
    "board",
    "compare_view",
    "figure",
    "place_charts",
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
        )


def board(db: Session, access: Access, kind: ScopeKind, scope_id: str) -> Board:
    """Return the board of a network, a run folder or a run comparison."""
    return _Scope(db, access, kind, scope_id).board()


class CompareView(NamedTuple):
    members: list[ComparedMember]
    board: Board


def compare_view(db: Session, access: Access, run_id: str) -> CompareView:
    """Return a run's compare members and board, from one walk of its records."""
    members = run_members(db, access.project, project_run(db, access.project, run_id))
    view = open_compare(db, access, run_id, members)
    return CompareView(members, _Scope(db, access, "compare", run_id, view).board())


def _merged_match(
    scope: _Scope, entry: str
) -> tuple[BoardFigure | None, list[BoardFigure]]:
    """Return the figure an entry id or slug names, and all merged figures."""
    stored = scope.stored()
    merged, _ = merge(scope.entries, stored.rows)
    figures = scope.with_documents(merged, stored)
    found = next((f for f in figures if entry in {f.entry_id, f.slug}), None)
    return found, figures


def figure(
    db: Session, access: Access, kind: ScopeKind, scope_id: str, entry: str
) -> BoardFigure:
    """Return the figure on a board a slug or an entry id names.

    Else `NotFoundError`.
    """
    found, _ = _merged_match(_Scope(db, access, kind, scope_id), entry)
    if found is None:
        msg = f"Entry {entry!r} is not on this board."
        raise NotFoundError(msg)
    return found


_LISTED = 20


def resolve_figure(
    db: Session,
    access: Access,
    kind: ScopeKind,
    scope_id: str,
    item: str,
) -> BoardFigure:
    """Return the figure `item` (an entry id or slug) names on a board.

    A skipped or hidden recipe raises `UnprocessableError`, an unknown item
    `NotFoundError` with the entry ids on the board.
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


def _validate(scope: _Scope, access: Access, items: list[PlaceItem]) -> None:
    """Pass 1: refuse the whole batch on the first bad item, writing nothing."""
    known = set(scope.catalogue) | {str(r.id) for r in scope.rows() if r.slug is None}
    for index, item in enumerate(items):
        if isinstance(item, PlaceEntry):
            _check_entry(scope, index, item)
            continue
        KINDS[scope.kind].check_item(scope, access, f"Item {index}", item)
        replace = item.replace
        if replace is not None and replace not in known:
            msg = f"Item {index} replaces {replace!r}, which is not on the board."
            raise NotFoundError(msg)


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


def _point_at(scope: _Scope, item: PlaceEntry) -> PlacedEntry:
    """Answer with the figure `item` points at, restoring it if it was hidden."""
    if item.entry in _hidden_slugs(scope):
        _set_shown(scope, item.entry, shown=True)
    return _placed(scope, _figure(scope, item.entry), existing=True)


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
        return _point_at(scope, item)
    rows = scope.rows()
    key = fingerprint(item.definition)
    figures, hidden = scope.merged()

    for figure in figures:
        if figure.entry_id != item.replace and fingerprint(figure.definition) == key:
            return _placed(scope, figure, existing=True)

    for slot in hidden:
        entry = scope.catalogue.get(slot.slug)
        if (
            entry is not None
            and slot.slug != item.replace
            and fingerprint(_drawn(entry)) == key
        ):
            _set_shown(scope, slot.slug, shown=True)
            return _placed(scope, _figure(scope, slot.slug), existing=True)

    by_slug = {r.slug: r for r in rows if r.slug is not None}
    target = next((r for r in rows if str(r.id) == item.replace), None)
    body = ChartBody(definition=item.definition, caption=item.caption)
    DOCUMENT_KINDS["chart"].check(body)

    if item.replace in scope.catalogue:
        entry_id = item.replace
        done = _write_slot(
            scope, entry_id, by_slug.get(entry_id), body, message_id, key=key
        )
    elif target is not None:
        done = _save(scope, target, body, message_id)
        entry_id = str(target.id)
    else:
        document = _create(scope, title or title_of(item.definition), body, message_id)
        row = scope.new_row(origin=origin, document_id=document.id)
        done = _Done(document.id, "created")
        entry_id = str(row.id)
    scope.db.flush()
    return _placed(scope, _figure(scope, entry_id), existing=False, done=done)


class _Done(NamedTuple):
    """The document a placement wrote to, and whether it made it or added a version."""

    document_id: uuid.UUID | None
    action: Literal["created", "edited"] | None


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


def _save(
    scope: _Scope, row: BoardEntry, body: ChartBody, message_id: uuid.UUID | None
) -> _Done:
    """Append `body` as the next version of the row's document, without committing."""
    if row.document_id is None:
        raise AssertionError(row.id)
    document = store.lock(scope.db, row.document_id)
    newest = store.current(scope.db, [document.id])[document.id]
    if store.dump(body) == newest.body:
        return _Done(document.id, None)
    document.name = name_after(
        "chart", document.name, ChartBody.model_validate(newest.body), body
    )
    store.append(
        scope.db,
        document,
        body,
        author_id=scope.access.user.id,
        message_id=message_id,
    )
    return _Done(document.id, "edited")


def _write_slot(
    scope: _Scope,
    slug: str,
    row: BoardEntry | None,
    body: ChartBody,
    message_id: uuid.UUID | None,
    *,
    key: str,
) -> _Done:
    """Point the catalogue slot `slug` at the placed body, or back at its own.

    An adjusted slot takes even its own body as a new version of its document, so
    undoing the turn brings the adjustment back.
    """
    if row is not None and row.document_id is not None:
        return _save(scope, row, body, message_id)
    if key == fingerprint(_drawn(scope.catalogue[slug])):
        _set_shown(scope, slug, shown=True)
        return _Done(None, None)
    document = _create(scope, scope.catalogue[slug].title, body, message_id)
    if row is None:
        scope.new_row(slug=slug, origin=EntryOrigin.ADJUSTED, document_id=document.id)
    else:
        row.document_id = document.id
        row.origin = EntryOrigin.ADJUSTED
    return _Done(document.id, "created")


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
    scope = _Scope(db, access, kind, scope_id)
    try:
        _validate(scope, access, items)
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
    """Add a figure the user chose, titled by them, then the new board."""
    require(access, ProjectRole.EDITOR)
    scope = _Scope(db, access, kind, scope_id)
    place = PlaceDefinition(definition=item.definition, caption=item.caption)
    try:
        _validate(scope, access, [place])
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
    """Store the appended entries in `entry_ids` order, then the new board."""
    require(access, ProjectRole.EDITOR)
    scope = _Scope(db, access, kind, scope_id)
    rows = {str(r.id): r for r in scope.rows()}
    figures, _ = scope.merged()
    appended = {f.entry_id: rows[f.entry_id] for f in figures if f.slug is None}
    if len(entry_ids) != len(set(entry_ids)) or set(entry_ids) != set(appended):
        msg = "The order must list every appended entry on the board exactly once."
        raise UnprocessableError(msg)
    for position, entry_id in enumerate(entry_ids):
        appended[entry_id].position = position
    db.commit()
    return scope.board()


def remove_entry(
    db: Session, access: Access, kind: ScopeKind, scope_id: str, entry_id: str
) -> Board:
    """Hide a catalogue slot or delete an appended row, then the new board."""
    require(access, ProjectRole.EDITOR)
    scope = _Scope(db, access, kind, scope_id)
    rows = scope.rows()
    figures, _ = scope.merged()
    figure = next((f for f in figures if f.entry_id == entry_id), None)
    if figure is None:
        msg = f"No entry {entry_id!r} on this board."
        raise NotFoundError(msg)
    if figure.slug is None:
        db.delete(next(r for r in rows if str(r.id) == entry_id))
    else:
        _set_shown(scope, figure.slug, shown=False)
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
