"""`resolver` is the one place a backend row becomes a `ComputeBackend`."""

from __future__ import annotations

from collections.abc import Callable

from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.models import BackendType, ComputeBackendRow
from pypsa_app.backend.process_state import Holder
from pypsa_app.backend.services.runs.backends_file import (
    SlurmSshBackendSpec,
    load_backends_file,
)
from pypsa_app.backend.services.runs.compute import ComputeBackend, slurm_transport
from pypsa_app.backend.services.runs.compute.adapter import (
    ComputeAdapter,
    slurm_backend,
)
from pypsa_app.backend.settings import settings

__all__ = [
    "BackendResolver",
    "compute_backend_for",
    "resolve_backend",
    "resolver",
]


def compute_backend_for(row: ComputeBackendRow) -> ComputeBackend:
    """Return the `ComputeBackend` for a row, `local` or `slurm-ssh` per its entry.

    An inactive row is refused.
    """
    if not row.is_active:
        msg = f"backend {row.name} is inactive"
        raise UnavailableError(msg)

    if row.type == BackendType.LOCAL:
        return ComputeAdapter.from_settings()

    if row.type == BackendType.SLURM_SSH:
        for spec in load_backends_file(settings.backends_file_path):
            if isinstance(spec, SlurmSshBackendSpec) and spec.name == row.name:
                return slurm_backend(slurm_transport(spec), spec)
        msg = f"backend {row.name!r} is not declared in the backends file"
        raise UnavailableError(msg)

    msg = f"backend type {row.type} is not available yet"
    raise UnavailableError(msg)


type BackendResolver = Callable[[ComputeBackendRow], ComputeBackend]

resolver: Holder[BackendResolver] = Holder(lambda: compute_backend_for)


def resolve_backend(row: ComputeBackendRow) -> ComputeBackend:
    """Return the `ComputeBackend` for a row through the installed resolver."""
    return resolver.current()(row)
