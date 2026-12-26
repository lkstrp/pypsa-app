"""The user's stage (a row of up to three tab groups) as the model reads it."""

from __future__ import annotations

import contextlib
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, NamedTuple
from urllib.parse import quote, unquote

from pydantic import ValidationError
from sqlalchemy import select

from pypsa_app.backend.errors import (
    ForbiddenError,
    NotFoundError,
    UnprocessableError,
)
from pypsa_app.backend.models import Document, Run
from pypsa_app.backend.schemas.address import DOCUMENT_KINDS, Address
from pypsa_app.backend.schemas.agent import (
    FULL,
    LayoutAdd,
    LayoutChild,
    LayoutPane,
    LayoutPart,
    LayoutSplit,
    MessageContext,
    StageNode,
    StagePane,
    StageSurface,
    StageTab,
    flat_groups,
)
from pypsa_app.backend.services.boards.address import resolve_address
from pypsa_app.backend.services.documents import reports as report_documents
from pypsa_app.backend.services.documents import service as documents
from pypsa_app.backend.services.documents import store
from pypsa_app.backend.services.projects import files
from pypsa_app.backend.workdir.tree import resolve_visible

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.services.access.policy import Access


@dataclass(frozen=True)
class TurnView:
    """What the user had on screen when sending the prompt."""

    focused_report_id: uuid.UUID | None = None
    # The rendered stage block for the instructions.
    line: str | None = None
    stage: StageNode | None = None


_WORDS = {2: ["left", "right"], 3: ["left", "middle", "right"]}


def _key(surface: StageSurface) -> tuple[str, str]:
    return surface.kind, surface.id


def _widest[P: StagePane | LayoutPane](groups: list[tuple[P, int]]) -> P | None:
    """Return the widest group, the leftmost on a tie."""
    best: tuple[P, int] | None = None
    for g in groups:
        if best is None or g[1] > best[1]:
            best = g
    return None if best is None else best[0]


def roles[P: StagePane | LayoutPane](
    groups: list[tuple[P, int]], pinned: set[tuple[str, str]]
) -> tuple[P | None, P | None]:
    """Return the main and side group.

    Main is the widest group that is not pinned (all tabs pinned), else the widest.
    Side is the widest other group that is not pinned.
    """
    free = [(g, n) for g, n in groups if not all(_key(t) in pinned for t in g.tabs)]
    main = _widest(free) or _widest(groups)
    side = _widest([(g, n) for g, n in free if g is not main])
    return main, side


def compare_halves(surface: StageSurface) -> tuple[StageSurface, StageSurface] | None:
    """Split a compare surface id into its two halves, None if it is malformed."""
    if surface.kind != "compare":
        return None
    parts = surface.id.split("|")
    if len(parts) != 2:  # noqa: PLR2004 - a compare has two sides
        return None
    halves = []
    for part in parts:
        kind, sep, ident = part.partition(":")
        if not sep or kind == "compare":
            return None
        try:
            halves.append(StageSurface(kind=kind, id=unquote(ident)))
        except ValidationError:
            return None
    return halves[0], halves[1]


# Documents that open as their own tab: no sections, never half of a compare.
ITEM_KINDS: frozenset = frozenset({"chart", "table"})

_NO_ITEM_COMPARE = (
    "A chart or table tab shows one figure or table, so it cannot be half of a compare."
)


def compare_of(a: StageSurface, b: StageSurface) -> StageSurface:
    """Return the compare surface of two surfaces, ids encoded as the browser does."""
    if "compare" in (a.kind, b.kind):
        msg = "A compare surface cannot hold another compare."
        raise StageError(msg)
    if {a.kind, b.kind} & ITEM_KINDS:
        raise StageError(_NO_ITEM_COMPARE)
    if _key(a) == _key(b):
        # The browser drops a compare whose halves are equal.
        msg = "A compare needs two different surfaces."
        raise StageError(msg)

    def half(s: StageSurface) -> str:
        return f"{s.kind}:{quote(s.id, safe=SAFE)}"

    return StageSurface(kind="compare", id=f"{half(a)}|{half(b)}")


# What `encodeURIComponent` leaves alone.
SAFE = "-_.!~*'()"


_Documents = dict[tuple[str, str], Document]


def _name(tab: StageTab, found: _Documents) -> tuple[str, str] | None:
    """Return the tab's readable name and address id, None for a document to hide."""
    if tab.kind == "compare":
        halves = compare_halves(tab)
        if halves is None:
            return "Compare", tab.id
        names = [_name(StageTab(kind=h.kind, id=h.id), found) for h in halves]
        if any(n is None for n in names):
            return None
        label = ", ".join(n[0] for n in names if n)
        address = "|".join(
            f"{h.kind}:{quote(n[1], safe=SAFE)}"
            for h, n in zip(halves, names, strict=True)
            if n
        )
        return f"Compare \N{MIDDLE DOT} {label}", address
    if tab.kind != "report" and tab.kind not in ITEM_KINDS:
        return tab.id.rsplit("/", 1)[-1] or tab.id or tab.kind, tab.id
    document = found.get((tab.kind, tab.id))
    if document is None:
        return None
    return document.name, str(document.slug) if tab.kind == "report" else tab.id


def _where(section: str, item: str | None) -> str:
    return f"#{section}/{item}" if item else f"#{section}"


def _marks(tab: StageTab, *, shown: bool) -> list[str]:
    marks = []
    if shown:
        marks.append("shown")
        if tab.section:
            marks.append(f"open at {_where(tab.section, tab.item)}")
    if tab.pinned:
        marks.append("pinned")
    if tab.by_assistant:
        marks.append("placed by the assistant")
    return marks


def _document_ids(tab: StageSurface) -> list[uuid.UUID]:
    halves = compare_halves(tab) or (tab,)
    ids = []
    for h in halves:
        if h.kind == "report" or h.kind in ITEM_KINDS:
            with contextlib.suppress(ValueError):
                ids.append(uuid.UUID(h.id))
    return ids


def describe_stage(
    db: Session, project_id: uuid.UUID, context: MessageContext
) -> TurnView:
    """Return the stage block for the instructions, and the focused group's report.

    A document that is not in ``project_id`` is left out.
    """
    if context.stage is None:
        return TurnView(line="The user's stage is empty.")
    stage = context.stage
    groups = flat_groups(stage)
    wanted = {i for g, _ in groups for t in g.tabs for i in _document_ids(t)}
    found = (
        {
            (d.kind, str(d.id)): d
            for d in db.scalars(
                select(Document).where(
                    Document.project_id == project_id,
                    Document.id.in_(wanted),
                )
            )
        }
        if wanted
        else {}
    )
    focused = (
        context.focused if context.focused and context.focused <= len(groups) else None
    )
    count = len(groups)
    head = f"The user's stage has {count} group{'s' if count != 1 else ''}."
    if focused is not None:
        head += f" The last-used group is group {focused}."
    lines = [head]
    focused_report: uuid.UUID | None = None
    pinned = {_key(t) for g, _ in groups for t in g.tabs if t.pinned}
    main, side = roles(groups, pinned)
    words = _WORDS.get(count, [])
    for n, (group, _) in enumerate(groups, 1):
        notes = [*words[n - 1 : n]]
        if group is main:
            notes.append("main")
        elif group is side:
            notes.append("side")
        if n == focused:
            notes.append("last used")
        where = f" ({', '.join(notes)})" if notes else ""
        lines.append(f"group {n}{where}:")
        for i, tab in enumerate(group.tabs):
            named = _name(tab, found)
            if named is None:
                continue
            name, address = named
            shown = i == group.active
            marks = _marks(tab, shown=shown)
            if shown and n == focused and tab.kind == "report":
                focused_report = found[_key(tab)].id
            suffix = f" ({', '.join(marks)})" if marks else ""
            lines.append(f'- {tab.kind} "{name}", address {tab.kind}:{address}{suffix}')
    return TurnView(
        focused_report_id=focused_report,
        line="\n".join(lines),
        stage=stage,
    )


class StageError(Exception):
    """A stage change the model asked for that cannot be made."""


def _short(surface: StageSurface) -> str:
    ident = surface.id.rsplit("/", 1)[-1] or surface.id
    with contextlib.suppress(ValueError):
        ident = uuid.UUID(ident).hex[:4]
    return f"{surface.kind} {ident}" if ident else surface.kind


# Kinds the client's ``descriptorOf`` maps, any other kind is dropped there.
STAGE_SURFACE_KINDS = frozenset(
    {
        "report",
        "run",
        "network",
        "inputs",
        "file",
        "map",
        "home",
        "compare",
        *ITEM_KINDS,
    }
)


def _resolve_compare(
    db: Session, access: Access, ident: str
) -> tuple[StageSurface, str]:
    """Check each half of a compare with the single-surface rules.

    A half is resolved before it becomes a surface, so a report may be a slug.
    """
    halves = ident.split("|")
    if len(halves) != 2 or any(h.startswith("compare:") for h in halves):  # noqa: PLR2004 - a compare has two sides
        msg = (
            "A compare is compare:<kind>:<id>|<kind>:<id>, ids URI-encoded, "
            "and cannot hold another compare."
        )
        raise UnprocessableError(msg)
    if {h.partition(":")[0] for h in halves} & ITEM_KINDS:
        raise UnprocessableError(_NO_ITEM_COMPARE)
    (a, a_name), (b, b_name) = (resolve_surface(db, access, unquote(h)) for h in halves)
    if _key(a) == _key(b):
        msg = "A compare needs two different surfaces."
        raise UnprocessableError(msg)
    return compare_of(a, b), f"compare {a_name} and {b_name}"


def _file_path(db: Session, project: Project, ident: str) -> str:
    """Return the normalized path of a current file of the project.

    A path a live run holds back passes, since nothing tells whether it exists.
    """
    path = files.normalize(ident)
    try:
        # Refused first, since under a live run `peek` calls any path it lacks `live`.
        target = resolve_visible(project, path, must_exist=False, fetch=False)
        found = (
            path != ""
            and not target.is_dir()
            and files.peek(db, project, [path])[0].state != "missing"
        )
    except (ForbiddenError, NotFoundError):
        found = False
    if not found:
        msg = f"No file {ident!r} in this project."
        raise UnprocessableError(msg)
    return path


def _run_id(db: Session, project: Project, ident: str) -> str:
    try:
        run = db.get(Run, uuid.UUID(ident))
    except ValueError:
        run = None
    if run is None or run.project_id != project.id:
        msg = f"No run {ident!r} in this project."
        raise UnprocessableError(msg)
    return str(run.id)


def resolve_surface(db: Session, access: Access, text: str) -> tuple[StageSurface, str]:
    """Parse a ``kind:id`` string as a surface with the id the browser uses, and a name.

    A report may be named by slug or UUID, comes back as its UUID, and must be the
    project's; a chart or table is a document of the project; a run must exist in
    the project, and a file comes back with its normalized path. Any other kind in
    ``STAGE_SURFACE_KINDS`` passes through, one without an id such as ``home:``
    too; unknown kinds are refused.
    """
    kind, sep, ident = text.partition(":")
    if not sep:
        msg = f"{text!r} is not a surface; write it as kind:id, such as report:<slug>"
        raise UnprocessableError(msg)
    if kind not in STAGE_SURFACE_KINDS:
        valid = ", ".join(sorted(STAGE_SURFACE_KINDS))
        msg = f"{kind!r} is not a surface kind; use one of: {valid}"
        raise UnprocessableError(msg)
    name = None
    if kind == "compare":
        return _resolve_compare(db, access, ident)
    if kind in DOCUMENT_KINDS and "@" in ident:
        msg = f"A tab shows the newest version; name the {kind} without @version."
        raise UnprocessableError(msg)
    if kind == "report":
        try:
            report = store.get(db, access.project.id, uuid.UUID(ident), "report")
        except ValueError:
            report = report_documents.resolve_slug(db, access, ident)
        except NotFoundError as e:
            raise report_documents.ReportNotFoundError(
                ident, report_documents.candidates(db, access)
            ) from e
        ident, name = str(report.id), report.slug
    elif kind in ITEM_KINDS:
        document = documents.resolve(db, access, Address(surface=text))
        ident, name = str(document.id), document.name
    elif kind == "run":
        ident = _run_id(db, access.project, ident)
    elif kind == "file":
        ident = _file_path(db, access.project, ident)
    try:
        surface = StageSurface(kind=kind, id=ident)
    except ValidationError as e:
        msg = f"{text!r} is not a valid surface: {e.errors()[0]['msg']}"
        raise UnprocessableError(msg) from e
    return surface, f"{kind} {name}" if name else _short(surface)


# The sections the browser declares per surface kind.
SURFACE_SECTIONS: dict[str, tuple[str, ...]] = {
    "network": ("results", "map", "tables"),
    "inputs": ("inputs",),
    "file": ("figure",),
    "run": ("overview", "inputs", "compare", "execution", "outputs", "config"),
}


class Shown(NamedTuple):
    """A surface the assistant shows, with where it opens."""

    surface: StageSurface
    name: str
    section: str | None
    item: str | None


def resolve_shown(db: Session, access: Access, text: str) -> Shown:
    """Resolve ``kind:id`` or ``kind:id#section[/item]`` to what the stage opens.

    The item is the figure's entry id, so a slug and a row id name one value.
    """
    if "#" not in text:
        surface, name = resolve_surface(db, access, text)
        return Shown(surface, name, None, None)
    address = Address.parse(text)
    surface, name = resolve_surface(db, access, address.surface)
    if address.section is None:
        return Shown(surface, name, None, None)
    section = address.section
    sections = SURFACE_SECTIONS.get(surface.kind)
    if sections is None:
        msg = f"{text!r}: a {surface.kind!r} surface has no sections."
        raise UnprocessableError(msg)
    if section not in sections:
        msg = (
            f"{text!r}: {surface.kind!r} has no section {section!r}; "
            f"valid sections: {', '.join(sections)}."
        )
        raise UnprocessableError(msg)
    if address.item is None:
        return Shown(surface, name, section, None)
    figure = resolve_address(
        db,
        access,
        Address(
            surface=f"{surface.kind}:{surface.id}", section=section, item=address.item
        ),
    )
    return Shown(surface, name, section, figure.entry_id)


_WHEN = "applies as the call ends"


class StagePlan:
    """The groups the assistant is building over a turn, seeded from the user's.

    Positions are 1-based, left to right. `adds` lists what the turn placed, so
    the browser can apply it without replacing the user's layout, and `opened`
    the adds that put a new tab on the stage rather than bringing one forward.
    `lines` tells the model what each call did.
    """

    def __init__(self, stage: StageNode | None) -> None:
        seeded = [] if stage is None else flat_groups(stage)
        self.groups: list[LayoutPane] = []
        self.sizes: list[int] = []
        for group, size in seeded:
            tabs = [StageSurface(kind=t.kind, id=t.id) for t in group.tabs]
            self.groups.append(LayoutPane(type="pane", tabs=tabs, active=group.active))
            self.sizes.append(size)
        self.pinned = {(t.kind, t.id) for g, _ in seeded for t in g.tabs if t.pinned}
        self._reported = {(t.kind, t.id): t.section for g, _ in seeded for t in g.tabs}
        self.adds: list[LayoutAdd] = []
        self.opened: list[LayoutAdd] = []
        self.switched: set[str] = set()
        self.lines: list[str] = []

    def main(self) -> LayoutPane | None:
        """Return the widest group that is not pinned, the leftmost on a tie."""
        return roles(list(zip(self.groups, self.sizes, strict=True)), self.pinned)[0]

    def side(self) -> LayoutPane | None:
        """Return the widest other group that is not pinned, None when there is none."""
        return roles(list(zip(self.groups, self.sizes, strict=True)), self.pinned)[1]

    def position(self, group: LayoutPane) -> int:
        return next(i for i, g in enumerate(self.groups, 1) if g is group)

    def place(
        self,
        surface: StageSurface,
        slot: Literal["main", "side"] = "main",
        label: str | None = None,
        section: str | None = None,
        item: str | None = None,
    ) -> None:
        """Open ``surface`` as the front tab of the main or side group.

        ``section`` and ``item`` say where the tab opens. The browser places an
        item kind itself, so ``slot`` is ignored for one.
        """
        name = label or _short(surface)
        if section:
            name += f" at {_where(section, item)}"
        home = next((g for g in self.groups if surface in g.tabs), None)
        if home is not None:
            self._record(surface, slot, home, section, item)
            # An item opened this turn leaves the guessed group's shown tab alone.
            if surface.kind in ITEM_KINDS and any(
                a.surface == surface for a in self.opened
            ):
                self.lines.append(f"Requested {name} again, {_WHEN}.")
                return
            key = _key(surface)
            if section and key in self._reported and self._reported[key] != section:
                self.switched.add(f"{surface.kind}:{surface.id}")
            home.active = home.tabs.index(surface)
            self.lines.append(
                f"Requested {name} as the front tab of group {self.position(home)}, "
                f"{_WHEN}."
            )
            return
        if not self.groups:
            first = LayoutPane(type="pane", tabs=[surface], active=0)
            self.groups.append(first)
            self.sizes.append(FULL)
            self.adds.append(
                LayoutAdd(
                    surface=surface,
                    slot="side" if surface.kind in ITEM_KINDS else "main",
                    anchor=None,
                    section=section,
                    item=item,
                )
            )
            self.opened.append(self.adds[-1])
            self.lines.append(f"Requested {name} on the empty stage, {_WHEN}.")
            return
        if surface.kind in ITEM_KINDS:
            self._open_item(surface, name)
            return
        target, note = self.main(), ""
        if slot == "side":
            if (side := self.side()) is not None:
                target = side
            else:
                slot, note = "main", "There is no side group. "
        assert target is not None  # noqa: S101 - the stage has a group
        self._record(surface, slot, target, section, item)
        self.opened.append(self.adds[-1])
        target.tabs.append(surface)
        target.active = len(target.tabs) - 1
        self.lines.append(
            f"{note}Requested {name} as a tab of group {self.position(target)} "
            f"({slot}), {_WHEN}."
        )

    def _open_item(self, surface: StageSurface, name: str) -> None:
        group = self.side() or self.main()
        assert group is not None  # noqa: S101 - the stage has a group
        self._record(surface, "side", group, None, None)
        self.opened.append(self.adds[-1])
        # Where it lands is the browser's call, so no group's shown tab changes.
        group.tabs.append(surface)
        self.lines.append(
            f"Requested {name}, {_WHEN}. It opens beside the focused tab when the "
            "window has room, and otherwise as a tab in the same group."
        )

    def _record(
        self,
        surface: StageSurface,
        slot: Literal["main", "side"],
        group: LayoutPane,
        section: str | None,
        item: str | None,
    ) -> None:
        anchor: StageSurface | None = group.tabs[group.active]
        if surface.kind in ITEM_KINDS:
            slot, anchor = "side", None
        self.adds.append(
            LayoutAdd(
                surface=surface, slot=slot, anchor=anchor, section=section, item=item
            )
        )

    def part(self) -> LayoutPart:
        if not self.groups:
            msg = "The stage is still empty."
            raise StageError(msg)
        root: LayoutPane | LayoutSplit = (
            self.groups[0]
            if len(self.groups) == 1
            else LayoutSplit(
                type="split",
                dir="h",
                children=[
                    LayoutChild(node=g, size=n)
                    for g, n in zip(self.groups, self.sizes, strict=True)
                ],
            )
        )
        return LayoutPart(
            type="layout",
            layout=root.model_copy(deep=True),
            adds=[a.model_copy() for a in self.adds],
        )


__all__ = [
    "ITEM_KINDS",
    "STAGE_SURFACE_KINDS",
    "SURFACE_SECTIONS",
    "Shown",
    "StageError",
    "StagePlan",
    "TurnView",
    "compare_halves",
    "compare_of",
    "describe_stage",
    "resolve_shown",
    "resolve_surface",
    "roles",
]
