"""Resolve an address to the board figure it names."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.schemas.address import Address
from pypsa_app.backend.schemas.chart_inputs import normalized_path
from pypsa_app.backend.services.boards.kinds import project_run
from pypsa_app.backend.services.boards.service import point_entry, resolve_figure
from pypsa_app.backend.services.runs.folder import run_folder_of

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.boards import BoardFigure, RowChange, ScopeKind
    from pypsa_app.backend.services.access.policy import Access

__all__ = [
    "BOARD_SECTIONS",
    "address_of",
    "locate",
    "place_of",
    "point_at",
    "resolve_address",
]

BOARD_SECTIONS = {
    "network": ("results",),
    "inputs": ("inputs",),
    "run": ("inputs", "compare"),
    "file": ("figure",),
}
BOARD_FORMS = ", ".join(f"{k}:<id>#{s}" for k, v in BOARD_SECTIONS.items() for s in v)


def _view(db: Session, project: Project, address: Address) -> tuple[ScopeKind, str]:
    """Return the board kind and scope id the address opens."""
    kind, ident, section = address.kind, address.id, address.section
    if section not in BOARD_SECTIONS.get(kind, ()):
        msg = (
            f"{str(address)!r}: section {section!r} holds no figures; "
            f"figures live in {BOARD_FORMS}."
        )
        raise UnprocessableError(msg)
    if kind == "network":
        return "results", ident
    if kind == "inputs":
        return "inputs", ident
    if kind == "file":
        return "figure", ident
    run = project_run(db, project, ident)
    if section == "compare":
        return "compare", str(run.id)
    folder = run_folder_of(run)
    if folder is None:
        msg = f"Run {ident!r} has no run folder."
        raise NotFoundError(msg)
    return "inputs", folder


def locate(
    db: Session, access: Access, address: Address, *, draw_hidden: bool = False
) -> tuple[Address, BoardFigure]:
    """Return the figure `address`, which has an item, names, and its canonical address.

    A hidden figure is refused unless `draw_hidden`.
    """
    assert address.item is not None  # noqa: S101 - a bare section names no figure
    scope_kind, scope_id = _view(db, access.project, address)
    figure = resolve_figure(
        db, access, scope_kind, scope_id, address.item, draw_hidden=draw_hidden
    )
    return address_of(scope_kind, scope_id, figure.entry_id), figure


def point_at(
    db: Session, access: Access, place: Address, document_id: uuid.UUID
) -> RowChange:
    """Point the board figure `place` names at the chart document. No commit.

    An unadjusted recipe gets its slot's row.
    """
    assert place.item is not None  # noqa: S101 - a bare section names no figure
    scope_kind, scope_id = _view(db, access.project, place)
    return point_entry(db, access, scope_kind, scope_id, place.item, document_id)


def place_of(db: Session, project: Project, address: Address) -> Address | None:
    """Return `address` as its board spells it, None if it names no board figure.

    The figure is not looked up, its item is taken as written.
    """
    if address.item is None or address.section not in BOARD_SECTIONS.get(
        address.kind, ()
    ):
        return None
    try:
        scope_kind, scope_id = _view(db, project, address)
    except NotFoundError:
        return None
    return address_of(scope_kind, scope_id, address.item)


def resolve_address(db: Session, access: Access, address: Address) -> BoardFigure:
    """Return the figure `address`, which has an item, names, refusing a hidden one."""
    return locate(db, access, address)[1]


def address_of(kind: ScopeKind, scope_id: str, entry_id: str) -> Address:
    """Return the address of figure `entry_id` on the board `kind` of `scope_id`."""
    if kind == "results":
        surface = f"network:{normalized_path(scope_id)}"
        return Address(surface=surface, section="results", item=entry_id)
    if kind == "inputs":
        surface = f"inputs:{normalized_path(scope_id)}"
        return Address(surface=surface, section="inputs", item=entry_id)
    if kind == "figure":
        surface = f"file:{normalized_path(scope_id)}"
        return Address(surface=surface, section="figure", item=entry_id)
    return Address(surface=f"run:{scope_id}", section="compare", item=entry_id)
