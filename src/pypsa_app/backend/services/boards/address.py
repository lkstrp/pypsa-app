"""Resolve an address to the board figure it names."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.services.boards.kinds import project_run
from pypsa_app.backend.services.boards.service import resolve_figure
from pypsa_app.backend.services.runs.folder import run_folder_of

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.address import Address
    from pypsa_app.backend.schemas.boards import BoardFigure, ScopeKind
    from pypsa_app.backend.services.access.policy import Access

__all__ = ["resolve_address"]

_SECTIONS = {
    "network": ("results",),
    "inputs": ("inputs",),
    "run": ("inputs", "compare"),
}


def _view(db: Session, access: Access, address: Address) -> tuple[ScopeKind, str]:
    """Return the board kind and scope id the address opens."""
    kind, ident = address.kind, address.id
    sections = _SECTIONS.get(kind)
    section = address.section
    if sections is None or (section is None and kind == "run"):
        valid = ", ".join(f"{k}:<id>#{s}" for k, v in _SECTIONS.items() for s in v)
        msg = f"Address {str(address)!r} names no board; valid forms: {valid}."
        raise UnprocessableError(msg)
    if section is None:
        section = sections[0]
    if section not in sections:
        msg = (
            f"Address {str(address)!r}: {kind!r} has no section {section!r}; "
            f"valid sections: {', '.join(sections)}."
        )
        raise UnprocessableError(msg)
    if kind == "network":
        return "results", ident
    if kind == "inputs":
        return "inputs", ident
    run = project_run(db, access.project, ident)
    if section == "compare":
        return "compare", str(run.id)
    folder = run_folder_of(run)
    if folder is None:
        msg = f"Run {ident!r} has no run folder."
        raise NotFoundError(msg)
    return "inputs", folder


def resolve_address(db: Session, access: Access, address: Address) -> BoardFigure:
    """Return the figure `address` names; it must name an item."""
    scope_kind, scope_id = _view(db, access, address)
    if address.item is None:
        msg = f"Address {str(address)!r} names a board, not a figure; add '/<item>'."
        raise UnprocessableError(msg)
    return resolve_figure(db, access, scope_kind, scope_id, address.item)
