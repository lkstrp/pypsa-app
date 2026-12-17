"""`ComputeBackend` over any `JobSurface` plus a `Mirror`.

The jobs surface is the exec-host client, the in-process shell, or a shell over a
mirroring transport.

The only module under `pypsa_app` allowed to import runner's forbidden internals.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import (
    ConflictError,
    NotFoundError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.schemas.store import SnapshotPublish
from pypsa_app.backend.services.runs.compute import (
    BackendBusyError,
    ProfileError,
    PulledProposal,
    require_valid_job_id,
    require_valid_workdir,
)
from pypsa_app.backend.services.runs.compute.local import build_local_exec
from pypsa_app.backend.services.runs.compute.mirror import HubMirror
from pypsa_app.backend.services.store.snapshots import commit_proposal
from pypsa_app.backend.services.store.tier import durable_tier
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.paths import pixi_store_dir, store_dir
from runner.backend import ShellBackend, build_backend
from runner.config import DEFAULT_SNAKEMAKE_ARGS, RunnerConfig
from runner.errors import (
    EnvBusyError,
    EnvInstallError,
    ExecutorError,
    LaunchError,
    LocalRunsDisabledError,
    NoLockfileError,
    RunnerBusyError,
    RuntimeUnavailableError,
    TransportError,
    VmBusyError,
    VmHostError,
    VmImageError,
    WorkdirBusyError,
)
from runner.errors import JobNotFoundError as RunnerJobNotFoundError
from runner.exechost.client import ExecHostClient
from runner.models import HealthResponse
from runner.pixi import PixiLayout
from runner.sitetier import tier_root
from runner.transports.slurm_envs import RemoteEnvStore

if TYPE_CHECKING:
    from collections.abc import Iterator

    from pypsa_app.backend.services.runs.compute import (
        ComputeBackend,
        Mirror,
        ProposalState,
    )
    from pypsa_app.backend.services.runs.compute.kinds.slurm_ssh import (
        SlurmSshBackendSpec,
    )
    from pypsa_app.backend.settings import RunsSettings
    from runner.control import Stream
    from runner.envstore import EnvRef
    from runner.models import (
        JobCreate,
        JobStatusResponse,
        Runtime,
        TailResponse,
        UsageSample,
    )
    from runner.protocols import JobSurface
    from runner.transports.slurm_ssh import SlurmSshTransport

__all__ = [
    "ComputeAdapter",
    "runner_config_from_settings",
    "slurm_backend",
    "slurm_runner_config",
]

logger = logging.getLogger(__name__)


def runner_config_from_settings(
    runs: RunsSettings, local_runtime: Runtime
) -> RunnerConfig:
    """Build runner's own config for a backend run in process, on `local_runtime`."""
    return RunnerConfig(
        local_runtime=local_runtime,
        pixi_path=runs.pixi_path,
        # Client args come after these, so an explicit --cores wins.
        default_snakemake_args=DEFAULT_SNAKEMAKE_ARGS,
        site_tier=tier_root(str(store_dir())),
        pixi=PixiLayout.from_root(str(pixi_store_dir())),
    )


def slurm_runner_config(
    spec: SlurmSshBackendSpec, local_runtime: Runtime
) -> RunnerConfig:
    """Runner's config for a `slurm-ssh` backend, its state under the remote root."""
    return RunnerConfig(
        local_runtime=local_runtime,
        pixi_path=f"{spec.remote_root}/.pixi/bin/pixi",
        site_tier=f"{spec.remote_root}/.cache",
        # Client args come after these, so an explicit --cores wins.
        default_snakemake_args=["--profile", spec.profile, *spec.snakemake_args],
    )


def slurm_backend(
    transport: SlurmSshTransport, spec: SlurmSshBackendSpec, local_runtime: Runtime
) -> ComputeBackend:
    """The `ComputeBackend` for a `slurm-ssh` spec, the transport also its `Mirror`."""
    envs = RemoteEnvStore(transport, pixi_cache_dir=spec.pixi_cache_dir)
    shell = ShellBackend(transport, slurm_runner_config(spec, local_runtime), envs=envs)
    return ComputeAdapter(shell, mirror=transport)


def _pulled_body(document: dict[str, Any]) -> SnapshotPublish:
    """The publish body of a pulled proposal document, links and held paths included."""
    return SnapshotPublish(
        base_version=document["base_version"],
        bundle_hash=document["bundle_hash"],
        refs_digest=document["refs_digest"],
        origin_url=document["origin_url"],
        pinned_ref=document["pinned_ref"],
        run_id=document["run_id"],
        cause="run",
        files=document["files"],
        entries=document.get("entries", []),
        held=document.get("held", []),
    )


def _commit_pulled(job_id: str, pulled: PulledProposal) -> None:
    """Commit a pulled proposal in-process, the way the proposal route does."""
    document = pulled.document
    body = _pulled_body(document)
    with new_session() as db:
        commit_proposal(
            db,
            durable_tier(),
            uuid.UUID(document["project_id"]),
            body,
            caller_run_id=uuid.UUID(job_id),
            acknowledge=True,
            site_held=pulled.site_held,
        )
        db.commit()


@contextmanager
def _map_errors() -> Iterator[None]:
    """Translate runner's own exceptions to the error kinds.

    A `ValueError` here is a runner-side failure such as a corrupt control file.
    `VmHostError` and `VmImageError` can name a filesystem path, so they are
    logged at WARNING and replaced by a fixed client-facing detail.
    """
    try:
        yield
    except RunnerJobNotFoundError as exc:
        raise NotFoundError(str(exc)) from exc
    except (LaunchError, LocalRunsDisabledError, RuntimeUnavailableError) as exc:
        raise UnavailableError(str(exc)) from exc
    except VmHostError as exc:
        logger.warning("Run VM host preflight failed", exc_info=True)
        msg = "the worker host cannot run microVMs"
        raise UnavailableError(msg) from exc
    except VmImageError as exc:
        logger.warning("Run VM guest image failed to load", exc_info=True)
        msg = "the run VM guest image failed to load"
        raise UnavailableError(msg) from exc
    except WorkdirBusyError as exc:
        raise ConflictError(str(exc)) from exc
    except (RunnerBusyError, VmBusyError) as exc:
        raise BackendBusyError(str(exc)) from exc
    except TransportError as exc:
        raise UnavailableError(str(exc)) from exc
    except EnvBusyError as exc:
        raise UnavailableError(str(exc)) from exc
    except (ProfileError, NoLockfileError, EnvInstallError) as exc:
        # Refusals a retry cannot fix, their detail is the run's reason.
        raise UnprocessableError(str(exc)) from exc
    except (ValueError, ExecutorError) as exc:
        raise UnavailableError(str(exc)) from exc


class ComputeAdapter:
    """`ComputeBackend` over a `JobSurface` and a `Mirror`.

    Starts the shell on the first verb, which probes the exec host's `/health`.
    """

    def __init__(self, shell: JobSurface, mirror: Mirror | None = None) -> None:
        self._shell = shell
        self._mirror: Mirror = mirror if mirror is not None else HubMirror()
        self._start_task: asyncio.Task[None] | None = None
        self._started = False

    @classmethod
    def from_settings(cls, *, local_runtime: Runtime) -> ComputeAdapter:
        """Build over the exec host if `runs.exec_host_url` is set, else in process."""
        if settings.runs.exec_host_url:
            secret = settings.runs.exec_host_secret
            assert secret is not None  # noqa: S101 the settings validator pairs it with the URL
            return cls(
                ExecHostClient(
                    settings.runs.exec_host_url,
                    secret,
                    expected_runtime=settings.resolved_exec_runtime,
                )
            )
        return cls(
            build_backend(
                runner_config_from_settings(settings.runs, local_runtime),
                local=build_local_exec(settings),
            )
        )

    @property
    def image_digest(self) -> str | None:
        return self._shell.image_digest

    async def start(self) -> None:
        """Start the shell once, concurrent callers share the one start."""
        if self._started:
            return
        if self._start_task is None:
            self._start_task = asyncio.ensure_future(self._shell.start())
        task = self._start_task
        try:
            await asyncio.shield(task)
        except BaseException:
            if self._start_task is task and task.done():
                self._start_task = None
            raise
        self._started = True

    async def _start_for_management(self) -> None:
        """Start the shell for a verb that starts no work, past a runtime mismatch.

        Status, tail, usage, cancel and delete must still reach the host that
        owns a job. The shell stays unverified, so its work verbs re-probe.
        """
        try:
            await self.start()
        except RuntimeUnavailableError as exc:
            logger.warning("Exec host runtime mismatch, managing jobs only: %s", exc)

    async def stop(self) -> None:
        """Stop the shell, also after a failed or in-flight start."""
        task, self._start_task = self._start_task, None
        self._started = False
        if task is not None:
            if not task.done():
                task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                if not task.cancelled():
                    raise  # this stop was cancelled, not the start
            except Exception:
                logger.debug("shell start failed before stop", exc_info=True)
        await self._shell.stop()

    async def ensure_env(self, workdir: str) -> EnvRef | None:
        require_valid_workdir(workdir)
        with _map_errors():
            await self.start()
            return await self._shell.ensure_env(workdir)

    async def create(
        self, job_id: str, spec: JobCreate
    ) -> tuple[JobStatusResponse, bool]:
        require_valid_job_id(job_id)
        with _map_errors():
            await self.start()
            return await self._shell.create(job_id, spec)

    async def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        require_valid_workdir(workdir)
        with _map_errors():
            await self._start_for_management()
            return await self._shell.status(job_id, workdir)

    async def tail(
        self,
        job_id: str,
        workdir: str,
        stream: Stream,
        offset: int,
        limit: int = 65536,
    ) -> TailResponse:
        require_valid_workdir(workdir)
        with _map_errors():
            await self._start_for_management()
            return await self._shell.tail(job_id, workdir, stream, offset, limit)

    async def cancel(self, job_id: str, workdir: str) -> JobStatusResponse:
        require_valid_workdir(workdir)
        with _map_errors():
            await self._start_for_management()
            return await self._shell.cancel(job_id, workdir)

    async def delete(self, job_id: str, workdir: str) -> None:
        require_valid_workdir(workdir)
        with _map_errors():
            await self._start_for_management()
            await self._shell.delete(job_id, workdir)

    async def usage(
        self, job_id: str, workdir: str, *, final: bool = False
    ) -> list[UsageSample]:
        require_valid_workdir(workdir)
        with _map_errors():
            await self._start_for_management()
            return await self._shell.usage(job_id, workdir, final=final)

    async def health(self) -> HealthResponse:
        """The health payload, `degraded` if unreachable or mismatched, never raises."""
        try:
            await self.start()
            return await self._shell.health()
        except RuntimeUnavailableError as exc:
            logger.warning("Exec host runtime mismatch: %s", exc)
            return HealthResponse(
                status="degraded",
                transport=True,
                runtime=settings.resolved_exec_runtime,
                detail=str(exc),
            )
        except (TransportError, ValueError) as exc:
            logger.warning("Exec host health probe failed", exc_info=True)
            return HealthResponse(
                status="degraded",
                transport=False,
                runtime=settings.resolved_exec_runtime,
                detail=str(exc),
            )

    async def deliver_proposal(self, job_id: str, workdir: str) -> ProposalState:
        with _map_errors():
            pulled = await self._mirror.deliver_proposal(job_id, workdir)
        if not isinstance(pulled, PulledProposal):
            return pulled
        try:
            await asyncio.to_thread(_commit_pulled, job_id, pulled)
        except UnprocessableError:
            logger.warning(
                "The hub refused the pulled proposal, the job retries",
                exc_info=True,
            )
            return "pending"
        try:
            await self._mirror.mark_delivered(job_id, workdir, pulled.document)
        except TransportError:
            logger.warning(
                "Marking the proposal delivered failed after the hub committed it",
                exc_info=True,
            )
        return "delivered"

    async def mark_delivered(
        self, job_id: str, workdir: str, document: dict[str, Any]
    ) -> None:
        with _map_errors():
            await self._mirror.mark_delivered(job_id, workdir, document)

    @property
    def shares_storage(self) -> bool:
        return self._mirror.shares_storage

    async def workdir_relative(self, workdir: str, path: str) -> str | None:
        with _map_errors():
            return await self._mirror.workdir_relative(workdir, path)

    async def read_workdir_tail(
        self, workdir: str, path: str, limit: int
    ) -> str | None:
        with _map_errors():
            return await self._mirror.read_workdir_tail(workdir, path, limit)
