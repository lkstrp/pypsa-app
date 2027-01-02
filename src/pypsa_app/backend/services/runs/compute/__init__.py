"""`ComputeBackend` is the seam between run orchestration and where a job runs.

The protocol's vocabulary is runner's own pydantic models
(`JobCreate`, `JobStatusResponse`, `TailResponse`) and its `Stream` literal,
so a caller (the run flow, later phases) speaks one language regardless of
which backend answers. `services/runs/compute/adapter.py`'s `ComputeAdapter` is
the one implementation. It wraps three surfaces: a `JobSurface` (the in-process
`runner.build_job_surface`, or the exec-host client), a `Mirror` for the
workdir's path and output verbs (`compute/mirror.py`'s `HubMirror` for the
`local` sentinel backend, or the `SlurmSshTransport` for a `slurm-ssh` one), and
the transport underneath the shell. `resolve.compute_backend_for` is the one place
a `ComputeBackendRow` becomes one of them.
"""

from __future__ import annotations

import logging
from pathlib import PurePath
from typing import TYPE_CHECKING, Protocol

from pypsa_app.backend.errors import (
    ErrorCode,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.services.runs.transfer import site_transfer
from runner import (
    DeliveryAnswer,
    DeliveryState,
    JobSurface,
    ProfileError,
    ProfileResources,
    SlurmSshTransport,
    TransportError,
    contained_path,
    open_slurm_site,
)
from runner import validate_job_id as _validate_job_id_format

if TYPE_CHECKING:
    import uuid

    from pypsa_app.backend.services.runs.compute.kinds.slurm_ssh import (
        SlurmSshBackendSpec,
    )

__all__ = [
    "BackendBusyError",
    "ComputeBackend",
    "DeliveryAnswer",
    "DeliveryState",
    "ExecHostMissingError",
    "Mirror",
    "ProfileError",
    "SlurmSshTransport",
    "contained_path",
    "require_valid_job_id",
    "require_valid_workdir",
    "resolve_profile",
    "slurm_transport",
    "validate_workdir",
]

logger = logging.getLogger(__name__)


class BackendBusyError(Exception):
    """The exec host has no free slot.

    Flow control for `run_job.launch`, which polls `create` on it. Never a
    client refusal, so not a `DomainError`.
    """

    def __init__(self, detail: str) -> None:
        self.detail = detail
        super().__init__(detail)


class ExecHostMissingError(UnavailableError):
    """No exec host is configured and the mode refuses in-process execution."""

    code = ErrorCode.EXEC_HOST_MISSING


class Mirror(Protocol):
    """How a backend's outputs and workdir paths reach the hub."""

    async def deliver_results(
        self, job_id: str, workdir: str, *, late: bool = False
    ) -> DeliveryAnswer:
        """Report where the run's results stand.

        A `late` call is one no run is waiting on, so it may take longer.
        """
        ...

    @property
    def shares_storage(self) -> bool:
        """Whether the workdir is the hub's own filesystem."""
        ...

    async def workdir_relative(self, workdir: str, path: str) -> str | None:
        """`path` relative to the execution root, `None` when it lies outside."""
        ...

    async def read_workdir_tail(
        self, workdir: str, path: str, limit: int
    ) -> str | None:
        """Last `limit` bytes of a regular file in the execution root, else `None`."""
        ...


class ComputeBackend(JobSurface, Mirror, Protocol):
    """Where a run's job executes, in-process or over SSH.

    Every `JobSurface` verb, `usage` included, async, plus the `Mirror` verbs
    that reach the run's outputs. `create` answers `(status, created)`, `created`
    false when the job id already existed.
    """


def validate_workdir(workdir: str) -> None:
    """Raise `ValueError` unless `workdir` is an absolute path.

    Shared by every adapter so a bad workdir is caught client-side, the same
    way regardless of which backend runs the job.
    """
    if not PurePath(workdir).is_absolute():
        msg = f"workdir must be an absolute path: {workdir!r}"
        raise ValueError(msg)


def require_valid_workdir(workdir: str) -> None:
    """`validate_workdir`, mapped to `UnprocessableError(...)`.

    Shared by every adapter so a bad workdir is caught client-side rather
    than each one mapping the same `ValueError` on its own.
    """
    try:
        validate_workdir(workdir)
    except ValueError as exc:
        raise UnprocessableError(str(exc)) from exc


def require_valid_job_id(job_id: str) -> None:
    """`runner.validate_job_id`, mapped to `UnprocessableError(...)`.

    Shared by every adapter for the same reason as `require_valid_workdir`.
    """
    try:
        _validate_job_id_format(job_id)
    except ValueError as exc:
        raise UnprocessableError(str(exc)) from exc


def slurm_transport(
    spec: SlurmSshBackendSpec, project_id: uuid.UUID | None
) -> SlurmSshTransport:
    """Return a `SlurmSshTransport` over a fresh `SshSession` for `spec`.

    It works in the mirror of `project_id`, in none when that is None.

    Sockets sit under `ssh_control_root()`, as a shared `/data` can refuse `link()`.
    A refused control root is an `UnavailableError`.
    """
    try:
        return open_slurm_site(
            name=spec.name,
            host=spec.host,
            user=spec.user,
            key_path=spec.key_path,
            known_hosts=spec.known_hosts,
            remote_root=spec.remote_root,
            profile=spec.profile,
            transfer=site_transfer(),
            project=None if project_id is None else str(project_id),
        )
    except TransportError as exc:
        raise UnavailableError(str(exc)) from exc


async def resolve_profile(transport: SlurmSshTransport) -> ProfileResources:
    """`transport.resolve_profile()`, a transport failure an `UnavailableError`.

    A `ProfileError` passes through, its prose is the caller's to show.
    """
    try:
        return await transport.resolve_profile()
    except TransportError as exc:
        raise UnavailableError(str(exc)) from exc
