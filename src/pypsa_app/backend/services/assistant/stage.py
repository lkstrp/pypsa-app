"""The user's stage (split panes with tabs) as the model reads it."""

from __future__ import annotations

import contextlib
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, cast, overload

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import Report, Run
from pypsa_app.backend.schemas.agent import (
    MAX_STAGE_PANES,
    LayoutAdd,
    LayoutChild,
    LayoutNode,
    LayoutPane,
    LayoutPart,
    LayoutSplit,
    MessageContext,
    StageChild,
    StageNode,
    StagePane,
    StageSurface,
    StageTab,
    panes_of,
)
from pypsa_app.backend.services.reports import document

if TYPE_CHECKING:
    from collections.abc import Mapping

    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.access.policy import Access


@dataclass(frozen=True)
class TurnView:
    """What the user had on screen when sending the prompt."""

    focused_report_id: uuid.UUID | None = None
    # The rendered stage block for the instructions.
    line: str | None = None
    stage: StageNode | None = None
    # 1-based position of the last-used pane.
    focused_pane: int | None = None


_WORDS = {
    ("h", 2): ["left", "right"],
    ("h", 3): ["left", "middle", "right"],
    ("h", 4): ["far left", "center left", "center right", "far right"],
    ("v", 2): ["top", "bottom"],
    ("v", 3): ["top", "middle", "bottom"],
    ("v", 4): ["top", "upper middle", "lower middle", "bottom"],
}


FULL = 100
# A child below this cannot give half of its size to a sibling.
MIN_SPLIT_SIZE = 2


@overload
def _walk(
    node: StageNode, size: int = ..., side: dict[str, str] | None = ...
) -> list[tuple[StagePane, int, dict[str, str]]]: ...
@overload
def _walk(
    node: LayoutNode, size: int = ..., side: dict[str, str] | None = ...
) -> list[tuple[LayoutPane, int, dict[str, str]]]: ...
def _walk(
    node: StageNode | LayoutNode,
    size: int = 100,
    side: dict[str, str] | None = None,
) -> (
    list[tuple[StagePane, int, dict[str, str]]]
    | list[tuple[LayoutPane, int, dict[str, str]]]
):
    """Each pane with its size in its parent split and its side per axis."""
    side = side or {}
    if node.type == "pane":
        return cast("list[tuple[StagePane, int, dict[str, str]]]", [(node, size, side)])
    out: list[tuple[StagePane | LayoutPane, int, dict[str, str]]] = []
    words = _WORDS[node.dir, len(node.children)]
    children: list[StageChild | LayoutChild] = list(node.children)
    for word, child in zip(words, children, strict=True):
        # The outermost split names the side on an axis.
        out += _walk(child.node, child.size, {node.dir: word} | side)
    return cast("list[tuple[StagePane, int, dict[str, str]]]", out)


@overload
def pane_positions(node: StageNode) -> list[StagePane]: ...
@overload
def pane_positions(node: LayoutNode) -> list[LayoutPane]: ...
def pane_positions(node: StageNode | LayoutNode) -> list[StagePane] | list[LayoutPane]:
    """Return the panes in reading order: depth first, children in order."""
    return panes_of(node)


def placement(node: StageNode | LayoutNode) -> list[str]:
    """One phrase per pane in reading order, such as "top right"."""
    return [
        " ".join(w for axis in ("v", "h") if (w := side.get(axis))) or "whole stage"
        for _, _, side in _walk(node)
    ]


def _name(tab: StageTab, reports: dict[uuid.UUID, Report]) -> tuple[str, str] | None:
    """Return the tab's readable name and address id, None for a report to hide."""
    if tab.kind != "report":
        return tab.id.rsplit("/", 1)[-1] or tab.id or tab.kind, tab.id
    report = reports.get(uuid.UUID(tab.id))
    return (report.name, report.slug) if report is not None else None


def describe_stage(
    db: Session, project_id: uuid.UUID, context: MessageContext
) -> TurnView:
    """Return the stage block for the instructions, and the focused pane's report.

    Report ids resolve against ``project_id`` in one query; a report that is not
    in the project is left out.
    """
    stage = context.stage
    if stage is None:
        return TurnView(line="The user's stage is empty.")
    walked = _walk(stage)
    wanted = {
        uuid.UUID(t.id)
        for pane, _, _ in walked
        for t in pane.tabs
        if t.kind == "report"
    }
    reports = (
        {
            r.id: r
            for r in db.scalars(
                select(Report).where(
                    Report.project_id == project_id, Report.id.in_(wanted)
                )
            )
        }
        if wanted
        else {}
    )
    focused = (
        context.focused if context.focused and context.focused <= len(walked) else None
    )
    count = len(walked)
    head = f"The user's stage has {count} pane{'s' if count != 1 else ''}."
    if focused is not None:
        head += f" The last-used pane is pane {focused}."
    lines = [head]
    focused_report: uuid.UUID | None = None
    phrases = placement(stage)
    for n, ((pane, size, _), phrase) in enumerate(zip(walked, phrases, strict=True), 1):
        last = ", last used" if n == focused else ""
        lines.append(f"pane {n} ({phrase}, {size}%){last}:")
        for i, tab in enumerate(pane.tabs):
            named = _name(tab, reports)
            if named is None:
                continue
            name, address = named
            marks = []
            if i == pane.active:
                marks.append("shown")
                if n == focused and tab.kind == "report":
                    focused_report = uuid.UUID(tab.id)
            if tab.pinned:
                marks.append("pinned")
            if tab.by_assistant:
                marks.append("placed by the assistant")
            suffix = f" ({', '.join(marks)})" if marks else ""
            lines.append(f'- {tab.kind} "{name}", address {tab.kind}:{address}{suffix}')
    return TurnView(
        focused_report_id=focused_report,
        line="\n".join(lines),
        stage=stage,
        focused_pane=focused,
    )


class StageError(Exception):
    """A stage change the model asked for that cannot be made."""


class PaneSpec(BaseModel):
    """One pane of an arrangement: a pane carried over by position, or a new one."""

    model_config = ConfigDict(extra="forbid")

    pane: int | None = Field(
        default=None, ge=1, description="Keep this pane of the current stage."
    )
    tabs: list[str] = Field(default_factory=list, max_length=50)
    show: str | None = None


class SplitSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    split: Literal["h", "v"]
    children: list[PaneSpec | SplitSpec] = Field(min_length=2, max_length=4)
    sizes: list[int] | None = None


SplitSpec.model_rebuild()

type Spec = PaneSpec | SplitSpec


def spec_surfaces(spec: Spec) -> list[str]:
    """Every surface string a spec names, in order."""
    if isinstance(spec, SplitSpec):
        return [s for child in spec.children for s in spec_surfaces(child)]
    return [*spec.tabs, *([spec.show] if spec.show else [])]


def _short(surface: StageSurface) -> str:
    ident = surface.id.rsplit("/", 1)[-1] or surface.id
    with contextlib.suppress(ValueError):
        ident = uuid.UUID(ident).hex[:4]
    return f"{surface.kind} {ident}" if ident else surface.kind


# Kinds the client's ``descriptorOf`` maps, any other kind is dropped there.
STAGE_SURFACE_KINDS = frozenset(
    {"report", "run", "network", "inputs", "map", "home", "library", "activity"}
)


def resolve_surface(db: Session, access: Access, text: str) -> tuple[StageSurface, str]:
    """Parse a ``kind:id`` string as a surface with the id the browser uses, and a name.

    A report may be named by slug or UUID and must be the project's; a run must
    exist in the project. Any other kind in ``STAGE_SURFACE_KINDS`` passes
    through, one without an id such as ``library:`` too; unknown kinds are refused.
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
    if kind == "report":
        try:
            report = db.get(Report, uuid.UUID(ident))
        except ValueError:
            report = document.resolve_report(db, access, ident)
        if report is None or report.project_id != access.project.id:
            raise document.ReportNotFoundError(
                ident, document.report_candidates(db, access)
            )
        ident, name = str(report.id), report.name
    elif kind == "run":
        try:
            run = db.get(Run, uuid.UUID(ident))
        except ValueError:
            run = None
        if run is None or run.project_id != access.project.id:
            msg = f"No run {ident!r} in this project."
            raise UnprocessableError(msg)
        ident = str(run.id)
    try:
        surface = StageSurface(kind=kind, id=ident)
    except ValidationError as e:
        msg = f"{text!r} is not a valid surface: {e.errors()[0]['msg']}"
        raise UnprocessableError(msg) from e
    return surface, f"{kind} {name}" if name else _short(surface)


def _seed(node: StageNode) -> LayoutNode:
    if isinstance(node, StagePane):
        tabs = [StageSurface(kind=t.kind, id=t.id) for t in node.tabs]
        active = min(node.active, len(tabs) - 1)
        return LayoutPane(type="pane", tabs=tabs, active=active, continues=tabs[active])
    return LayoutSplit(
        type="split",
        dir=node.dir,
        children=[LayoutChild(node=_seed(c.node), size=c.size) for c in node.children],
    )


def _unique(tabs: list[StageSurface]) -> list[StageSurface]:
    out: list[StageSurface] = []
    for tab in tabs:
        if tab not in out:
            out.append(tab)
    return out


def _with_shown(
    tabs: list[StageSurface], show: StageSurface | None, active: int
) -> tuple[list[StageSurface], int]:
    if show is None:
        return tabs, min(active, len(tabs) - 1)
    if show not in tabs:
        tabs = [*tabs, show]
    return tabs, tabs.index(show)


_WHEN = "applies when the reply ends"


class StagePlan:
    """The layout the assistant is building over a turn, seeded from the user's.

    Positions are 1-based in reading order of the latest layout, the one a tool
    result shows. `adds` stays a list while the turn only opened panes, so the
    browser can apply them without replacing the user's layout.
    """

    def __init__(self, stage: StageNode | None, focused: int | None = None) -> None:
        # None while the stage is empty.
        self.root: LayoutNode | None = None if stage is None else _seed(stage)
        panes = self.panes()
        # Held by identity so it survives the renumbering.
        self.focus = panes[focused - 1] if focused and focused <= len(panes) else None
        self.adds: list[LayoutAdd] | None = []
        self.lines: list[str] = []

    def panes(self) -> list[LayoutPane]:
        return [] if self.root is None else pane_positions(self.root)

    def pane_at(self, position: int | None) -> LayoutPane:
        """Return the pane at ``position``, else the focused one, else the first."""
        panes = self.panes()
        if not panes:
            msg = "The stage is empty; there are no panes yet."
            raise StageError(msg)
        if position is None:
            return next((p for p in panes if p is self.focus), panes[0])
        if not 1 <= position <= len(panes):
            msg = f"There is no pane {position}; the stage has {len(panes)}."
            raise StageError(msg)
        return panes[position - 1]

    def pane_showing(self, surface: StageSurface) -> LayoutPane | None:
        return next((p for p in self.panes() if surface in p.tabs), None)

    def position_of(self, surface: StageSurface) -> int:
        """Return the position of the first pane holding ``surface``."""
        pane = self.pane_showing(surface)
        if pane is None:
            msg = f"{surface.kind}:{surface.id} is not on the stage."
            raise StageError(msg)
        return self.position(pane)

    def position(self, pane: LayoutPane) -> int:
        return next(i for i, p in enumerate(self.panes(), 1) if p is pane)

    def _parent(
        self, target: LayoutNode, node: LayoutNode | None = None
    ) -> tuple[LayoutSplit, int] | None:
        node = node or self.root
        if node is None or node.type == "pane":
            return None
        for i, child in enumerate(node.children):
            if child.node is target:
                return node, i
            if found := self._parent(target, child.node):
                return found
        return None

    def add(
        self,
        surface: StageSurface,
        edge: Literal["right", "bottom"],
        of: int | None = None,
        label: str | None = None,
    ) -> None:
        """Open ``surface`` in a new pane beside or below the pane at ``of``."""
        if self.root is None and of is None:
            self._open_alone(surface, edge, label)
            return
        if len(self.panes()) >= MAX_STAGE_PANES:
            msg = (
                f"The stage already has {MAX_STAGE_PANES} panes; "
                "show it as a tab instead."
            )
            raise StageError(msg)
        anchor = self.pane_at(of)
        anchor_tab = anchor.tabs[anchor.active]
        # A surface sits in one pane, so one already on the stage moves, as the
        # browser replays it.
        if home := self.pane_showing(surface):
            if home is anchor and len(home.tabs) == 1:
                msg = (
                    f"{_short(surface)} is already alone in pane {self.position(home)}."
                )
                raise StageError(msg)
            self._take_out(home, surface)
        n = self.position(anchor)
        assert self.root is not None  # noqa: S101 - pane_at raised on an empty stage
        where = placement(self.root)[n - 1]
        new = LayoutPane(type="pane", tabs=[surface], active=0)
        axis = "h" if edge == "right" else "v"
        found = self._parent(anchor)
        if (
            found
            and found[0].dir == axis
            and found[0].children[found[1]].size >= MIN_SPLIT_SIZE
        ):
            split, i = found
            child = split.children[i]
            half = child.size // 2
            child.size -= half
            split.children.insert(i + 1, LayoutChild(node=new, size=half))
        else:
            wrapper = LayoutSplit(
                type="split",
                dir=axis,
                children=[
                    LayoutChild(node=anchor, size=50),
                    LayoutChild(node=new, size=50),
                ],
            )
            if found:
                found[0].children[found[1]].node = wrapper
            else:
                self.root = wrapper
        if self.adds is not None:
            self.adds.append(LayoutAdd(surface=surface, edge=edge, anchor=anchor_tab))
        word = "beside" if edge == "right" else "below"
        spot = "" if where == "whole stage" else f" ({where})"
        self.lines.append(
            f"Requested {label or _short(surface)} {word} pane {n}{spot}, {_WHEN}."
        )

    def _take_out(self, pane: LayoutPane, surface: StageSurface) -> None:
        """Remove ``surface`` from ``pane``, dropping the pane if that empties it."""
        i = pane.tabs.index(surface)
        pane.tabs.pop(i)
        if pane.tabs:
            active = pane.active - 1 if i < pane.active else pane.active
            pane.active = min(active, len(pane.tabs) - 1)
            return
        found = self._parent(pane)
        assert found is not None  # noqa: S101 - the anchor pane is never emptied
        split, j = found
        gone = split.children.pop(j)
        split.children[max(j - 1, 0)].size += gone.size
        if len(split.children) == 1:
            only = split.children[0].node
            if (outer := self._parent(split)) is None:
                self.root = only
            else:
                outer[0].children[outer[1]].node = only
        if self.focus is pane:
            self.focus = None

    def show_in(
        self, surface: StageSurface, of: int | None = None, label: str | None = None
    ) -> None:
        """Bring ``surface`` to the front where it is, else as a tab at ``of``."""
        if self.root is None and of is None:
            self._open_alone(surface, "right", label)
            return
        pane = self.pane_showing(surface) or self.pane_at(of)
        if surface not in pane.tabs:
            pane.tabs.append(surface)
        pane.active = pane.tabs.index(surface)
        self.adds = None
        self.lines.append(
            f"Requested {label or _short(surface)} as the front tab of pane "
            f"{self.position(pane)}, {_WHEN}."
        )

    def _open_alone(
        self,
        surface: StageSurface,
        edge: Literal["right", "bottom"],
        label: str | None,
    ) -> None:
        """Open ``surface`` as the only pane of the empty stage."""
        self.root = LayoutPane(type="pane", tabs=[surface], active=0)
        if self.adds is not None:
            self.adds.append(LayoutAdd(surface=surface, edge=edge))
        self.lines.append(
            f"Requested {label or _short(surface)} on the empty stage, {_WHEN}."
        )

    def arrange(self, spec: Spec, surfaces: Mapping[str, StageSurface]) -> None:
        """Replace the layout with ``spec``; ``surfaces`` resolves its strings.

        Built on copies, so a refused spec leaves the plan as it was.
        """
        old = self.panes()
        kept: dict[int, LayoutPane] = {}

        def build(node: Spec) -> LayoutNode:
            if isinstance(node, PaneSpec):
                return self._pane(node, old, kept, surfaces)
            if node.sizes is None:
                each, extra = divmod(FULL, len(node.children))
                sizes = [
                    each + (extra if i == 0 else 0) for i in range(len(node.children))
                ]
            else:
                sizes = node.sizes
                if len(sizes) != len(node.children) or min(sizes) < 1:
                    msg = "sizes needs one positive number per child"
                    raise StageError(msg)
                if sum(sizes) != FULL:
                    msg = "sizes must add up to 100"
                    raise StageError(msg)
            return LayoutSplit(
                type="split",
                dir=node.split,
                children=[
                    LayoutChild(node=build(c), size=size)
                    for c, size in zip(node.children, sizes, strict=True)
                ],
            )

        root = build(spec)
        placed = pane_positions(root)
        count = len(placed)
        if count > MAX_STAGE_PANES:
            msg = f"A stage has at most {MAX_STAGE_PANES} panes, this has {count}."
            raise StageError(msg)
        for i, pane in enumerate(placed, 1):
            for j, other in enumerate(placed[i:], i + 1):
                if twice := next((t for t in pane.tabs if t in other.tabs), None):
                    msg = (
                        f"{_short(twice)} is in panes {i} and {j}; a surface sits "
                        "in one pane, so list the other pane's tabs without it."
                    )
                    raise StageError(msg)
        self.focus = kept.get(id(self.focus))
        self.root = root
        self.adds = None
        self.lines.append(
            f"Requested a stage of {count} pane{'s' if count != 1 else ''}, {_WHEN}."
        )

    @staticmethod
    def _pane(
        spec: PaneSpec,
        old: list[LayoutPane],
        kept: dict[int, LayoutPane],
        surfaces: Mapping[str, StageSurface],
    ) -> LayoutPane:
        show = surfaces[spec.show] if spec.show else None
        if spec.pane is None:
            if not spec.tabs and show is None:
                msg = "A new pane needs tabs or a surface to show."
                raise StageError(msg)
            tabs, active = _with_shown(
                _unique([surfaces[t] for t in spec.tabs]), show, 0
            )
            return LayoutPane(type="pane", tabs=tabs, active=active)
        if not 1 <= spec.pane <= len(old):
            msg = f"There is no pane {spec.pane}; the stage has {len(old)}."
            raise StageError(msg)
        source = old[spec.pane - 1]
        if id(source) in kept:
            msg = f"Pane {spec.pane} is used twice."
            raise StageError(msg)
        # A new tab list starts at its first tab; the old index means nothing there.
        if spec.tabs:
            tabs, active = _unique([surfaces[t] for t in spec.tabs]), 0
        else:
            tabs, active = list(source.tabs), source.active
        tabs, active = _with_shown(tabs, show, active)
        pane = LayoutPane(
            type="pane", tabs=tabs, active=active, continues=source.continues
        )
        kept[id(source)] = pane
        return pane

    def part(self) -> LayoutPart:
        if self.root is None:
            msg = "The stage is still empty."
            raise StageError(msg)
        return LayoutPart(
            type="layout",
            layout=self.root.model_copy(deep=True),
            adds=None if self.adds is None else [a.model_copy() for a in self.adds],
            lines=list(self.lines),
        )


__all__ = [
    "STAGE_SURFACE_KINDS",
    "PaneSpec",
    "SplitSpec",
    "StageError",
    "StagePlan",
    "TurnView",
    "describe_stage",
    "pane_positions",
    "placement",
    "resolve_surface",
    "spec_surfaces",
]
