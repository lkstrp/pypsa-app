"""The one module that lists every backend kind.

Adding a kind means writing it and adding it to `KINDS`. Tests swap the whole
mapping through the `kinds` holder.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.process_state import Holder
from pypsa_app.backend.services.runs.compute.kinds.local import LocalKind
from pypsa_app.backend.services.runs.compute.kinds.slurm_ssh import SlurmSshKind

if TYPE_CHECKING:
    from collections.abc import Mapping

    from pypsa_app.backend.services.runs.compute.kinds.base import BackendKind

KINDS: tuple[BackendKind, ...] = (LocalKind(), SlurmSshKind())

kinds: Holder[Mapping[str, BackendKind]] = Holder(
    lambda: {kind.name: kind for kind in KINDS}
)


def kind_for(name: str) -> BackendKind | None:
    """Return the kind registered as `name`, None when there is none."""
    return kinds.current().get(name)


def file_kinds() -> list[BackendKind]:
    """Return the registered kinds a backends-file entry can name."""
    return [kind for kind in kinds.current().values() if kind.caps.file_configured]


def require_kind(name: str) -> BackendKind:
    """Return the kind registered as `name`, `UnavailableError` when there is none."""
    kind = kind_for(name)
    if kind is None:
        msg = f"backend kind {name!r} is not registered"
        raise UnavailableError(msg)
    return kind


__all__ = ["KINDS", "file_kinds", "kind_for", "kinds", "require_kind"]
