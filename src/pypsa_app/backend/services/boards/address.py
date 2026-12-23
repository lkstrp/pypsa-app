"""Resolve an address to the board figure it names."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.schemas.address import Address
from pypsa_app.backend.services.boards.kinds import project_run
from pypsa_app.backend.services.boards.service import resolve_figure
from pypsa_app.backend.services.runs.folder import run_folder_of

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.boards import BoardFigure, ScopeKind
    from pypsa_app.backend.services.access.policy import Access

__all__ = ["address_of", "resolve_address"]

BOARD_SECTIONS = {
    "network": ("results",),
    "inputs": ("inputs",),
    "run": ("inputs", "compare"),
}
BOARD_FORMS = ", ".join(f"{k}:<id>#{s}" for k, v in BOARD_SECTIONS.items() for s in v)


def _view(db: Session, access: Access, address: Address) -> tuple[ScopeKind, str]:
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
    run = project_run(db, access.project, ident)
    if section == "compare":
        return "compare", str(run.id)
    folder = run_folder_of(run)
    if folder is None:
        msg = f"Run {ident!r} has no run folder."
        raise NotFoundError(msg)
    return "inputs", folder


def resolve_address(db: Session, access: Access, address: Address) -> BoardFigure:
    """Return the figure `address`, which has an item, names, refusing a hidden one."""
    assert address.item is not None  # noqa: S101 - a bare section names no figure
    scope_kind, scope_id = _view(db, access, address)
    return resolve_figure(db, access, scope_kind, scope_id, address.item)


def address_of(kind: ScopeKind, scope_id: str, entry_id: str) -> Address:
    """Return the address of figure `entry_id` on the board `kind` of `scope_id`."""
    if kind == "results":
        return Address(surface=f"network:{scope_id}", section="results", item=entry_id)
    if kind == "inputs":
        return Address(surface=f"inputs:{scope_id}", section="inputs", item=entry_id)
    return Address(surface=f"run:{scope_id}", section="compare", item=entry_id)
