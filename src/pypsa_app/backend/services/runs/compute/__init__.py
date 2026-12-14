"""`ComputeBackend` is the seam between run orchestration and where a job runs.

The protocol's vocabulary is runner's own pydantic models
(`JobCreate`, `JobStatusResponse`, `TailResponse`) and its `Stream` literal,
so a caller (the run flow, later phases) speaks one language regardless of
which backend answers. `services/runs/compute/adapter.py`'s `ComputeAdapter` is
the one implementation. It wraps three surfaces: a `JobSurface` (the in-process
`runner.backend.ShellBackend`, or the exec-host client), a `Mirror` for the
workdir's path and output verbs (`compute/mirror.py`'s `HubMirror` for the
`local` sentinel backend, or the `SlurmSshTransport` for a `slurm-ssh` one), and
the transport underneath the shell. `compute_backend_for` is the one place a
`ComputeBackendRow` becomes one of them.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePath
from typing import TYPE_CHECKING, Any, Protocol

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import (
    BlobGoneError,
    NotFoundError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.models import BackendType, ComputeBackendRow, Project
from pypsa_app.backend.process_state import Holder
from pypsa_app.backend.services.store import read_snapshot
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.paths import local_store, read_project_identity
from pypsa_app.backend.workflows.profile import retrieved_rows
from runner.control import contained_path
from runner.control import validate_job_id as _validate_job_id_format
from runner.errors import TransportError
from runner.plugin.pypsa_app_snapshot.walk import tier_object
from runner.protocols import JobSurface
from runner.transports.slurm_ssh import (
    ProfileError,
    ProfileResources,
    ProposalState,
    PulledProposal,
    SlurmSshTransport,
)
from runner.transports.ssh import SshSession, SshTarget, ssh_control_root

if TYPE_CHECKING:
    from pypsa_app.backend.services.runs.backends_file import SlurmSshBackendSpec

__all__ = [
    "BackendBusyError",
    "BackendResolver",
    "ComputeBackend",
    "Mirror",
    "ProfileError",
    "ProposalState",
    "PulledProposal",
    "SlurmSshTransport",
    "compute_backend_for",
    "contained_path",
    "fetch_from_sites",
    "require_valid_job_id",
    "require_valid_workdir",
    "resolve_backend",
    "resolve_backend_to_stop",
    "resolve_profile",
    "resolver",
    "retrieved_roots",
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


class Mirror(Protocol):
    """How a backend's outputs and workdir paths reach the hub."""

    async def deliver_proposal(
        self, job_id: str, workdir: str
    ) -> ProposalState | PulledProposal:
        """Report where the run's site proposal stands.

        An ssh run's proposal comes back as a `PulledProposal` for the hub to commit.
        """
        ...

    async def mark_delivered(
        self, job_id: str, workdir: str, document: dict[str, Any]
    ) -> None:
        """Record on the backend that the hub committed the proposal."""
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
    false when the job id already existed. `deliver_proposal` answers a
    `ProposalState` here: the adapter commits a pulled proposal itself.
    """

    async def deliver_proposal(self, job_id: str, workdir: str) -> ProposalState:
        """Report where the run's site proposal stands."""
        ...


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
    """`runner.control.validate_job_id`, mapped to `UnprocessableError(...)`.

    Shared by every adapter for the same reason as `require_valid_workdir`.
    """
    try:
        _validate_job_id_format(job_id)
    except ValueError as exc:
        raise UnprocessableError(str(exc)) from exc


def retrieved_roots(workdir: str) -> tuple[str, ...]:
    """The root-anchored dirs the cluster owns, from the project's model profile.

    The workdir's identity stamp names the project. Needs no git listing, so the
    pull works whatever the hub's git state.
    """
    project_id = read_project_identity(Path(workdir))
    if project_id is None:
        return ()
    with new_session() as db:
        project = db.get(Project, project_id)
        rows = retrieved_rows(project) if project is not None else ()
    return tuple(f"/{row}" for row in rows)


def current_rows(workdir: str) -> bytes | None:
    """The workdir's project's current snapshot as the store API's JSON.

    None while the project has no version.
    """
    project_id = read_project_identity(Path(workdir))
    if project_id is None:
        return None
    with new_session() as db:
        try:
            snapshot = read_snapshot(db, project_id, None)
        except NotFoundError:
            return None
    return snapshot.model_dump_json().encode()


def slurm_transport(spec: SlurmSshBackendSpec) -> SlurmSshTransport:
    """A `SlurmSshTransport` over a fresh `SshSession` for `spec`.

    Sockets sit under `ssh_control_root()`, as a shared `/data` can refuse `link()`.
    A refused control root is an `UnavailableError`.
    """
    target = SshTarget(
        name=spec.name,
        host=spec.host,
        user=spec.user,
        key_path=spec.key_path,
        known_hosts=spec.known_hosts,
    )
    try:
        control_root = ssh_control_root()
    except TransportError as exc:
        raise UnavailableError(str(exc)) from exc
    return SlurmSshTransport(
        SshSession(target, control_root),
        remote_root=spec.remote_root,
        profile=spec.profile,
        roots=retrieved_roots,
        hub_tier=local_store().root,
        site_tier=f"{spec.remote_root}/.cache",
        current_rows=current_rows,
    )


async def _fetch_from_each(digest: str) -> tuple[bool, bool]:
    """Ask each ssh backend in turn: (one delivered it, one was unreachable)."""
    from pypsa_app.backend.services.runs.backends_file import (  # noqa: PLC0415
        load_backends_file,
    )

    unreachable = False
    for spec in load_backends_file(settings.backends_file_path):
        transport = slurm_transport(spec)
        try:
            if await transport.fetch_object(digest):
                return True, unreachable
        except (TransportError, UnavailableError):
            logger.warning(
                "Fetching an object from a cluster failed",
                exc_info=True,
                extra={"backend": spec.name},
            )
            unreachable = True
    return False, unreachable


def fetch_from_sites(digest: str) -> Path:
    """Fetch a blob from the first slurm-ssh backend that holds it, into the hub tier.

    Raises `BlobGoneError` when every backend answers that it lacks the blob, and
    `UnavailableError` when none had it and at least one was unreachable.
    """
    # Runs on a short-lived thread: the caller may sit in a thread with a loop.
    with ThreadPoolExecutor(max_workers=1) as pool:
        found, unreachable = pool.submit(asyncio.run, _fetch_from_each(digest)).result()
    if found:
        return tier_object(local_store().root, digest)
    if unreachable:
        msg = (
            "The cluster that holds this file is unreachable; "
            "open it again once the cluster is back"
        )
        raise UnavailableError(msg)
    msg = "This file is no longer on the cluster; the next run retrieves it again"
    raise BlobGoneError(msg)


async def resolve_profile(transport: SlurmSshTransport) -> ProfileResources:
    """`transport.resolve_profile()`, a transport failure an `UnavailableError`.

    A `ProfileError` passes through, its prose is the caller's to show.
    """
    try:
        return await transport.resolve_profile()
    except TransportError as exc:
        raise UnavailableError(str(exc)) from exc


def compute_backend_for(row: ComputeBackendRow) -> ComputeBackend:
    """The `ComputeBackend` for a row, `local` or `slurm-ssh` per its entry.

    An inactive row is refused.
    """
    if not row.is_active:
        msg = f"backend {row.name} is inactive"
        raise UnavailableError(msg)

    if row.type == BackendType.LOCAL:
        from pypsa_app.backend.services.runs.compute.adapter import (  # noqa: PLC0415
            ComputeAdapter,
        )

        return ComputeAdapter.from_settings()

    if row.type == BackendType.SLURM_SSH:
        from pypsa_app.backend.services.runs.backends_file import (  # noqa: PLC0415
            SlurmSshBackendSpec,
            load_backends_file,
        )
        from pypsa_app.backend.services.runs.compute.adapter import (  # noqa: PLC0415
            slurm_backend,
        )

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
    """The `ComputeBackend` for a row through the installed resolver."""
    return resolver.current()(row)


def resolve_backend_to_stop(row: ComputeBackendRow) -> ComputeBackend:
    """`resolve_backend`, but an inactive local row still reaches the exec host while
    one runs: RUNS_LOCAL_ENABLED=false retires the row with jobs maybe still on it.
    """
    if row.type == BackendType.LOCAL and not row.is_active and settings.exec_active:
        # A transient active view of the row, never added to a session.
        row = ComputeBackendRow(name=row.name, type=BackendType.LOCAL, is_active=True)
    return resolve_backend(row)
