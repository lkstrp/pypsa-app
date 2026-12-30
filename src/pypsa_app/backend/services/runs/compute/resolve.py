"""`resolver` is the one place a backend row becomes a `ComputeBackend`."""

from __future__ import annotations

import uuid
from collections.abc import Callable

from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.models import ComputeBackendRow
from pypsa_app.backend.process_state import Holder
from pypsa_app.backend.services.runs.backends_file import load_backends_file
from pypsa_app.backend.services.runs.compute import ComputeBackend
from pypsa_app.backend.services.runs.compute.kinds.registry import require_kind
from pypsa_app.backend.settings import settings

__all__ = [
    "BackendResolver",
    "compute_backend_for",
    "resolve_backend",
    "resolver",
]


def compute_backend_for(
    row: ComputeBackendRow, project_id: uuid.UUID
) -> ComputeBackend:
    """Return the `ComputeBackend` for a row, built by its kind.

    A file-configured kind reads its settings from the backends file entry of
    the row's name, any other kind uses its default settings.
    """
    kind = require_kind(row.type)
    if not kind.caps.file_configured:
        return kind.build(row, kind.spec(), project_id)

    for spec in load_backends_file(settings.backends_file_path):
        if isinstance(spec, kind.spec) and spec.name == row.name:
            return kind.build(row, spec, project_id)
    msg = f"backend {row.name!r} is not declared in the backends file"
    raise UnavailableError(msg)


type BackendResolver = Callable[[ComputeBackendRow, uuid.UUID], ComputeBackend]

resolver: Holder[BackendResolver] = Holder(lambda: compute_backend_for)


def resolve_backend(
    row: ComputeBackendRow, project_id: uuid.UUID, *, include_inactive: bool = False
) -> ComputeBackend:
    """Return the `ComputeBackend` for a row through the installed resolver.

    An inactive row is refused unless `include_inactive`.
    """
    if not row.is_active and not include_inactive:
        msg = f"backend {row.name} is inactive"
        raise UnavailableError(msg)
    return resolver.current()(row, project_id)
