"""The run spec a job reads from its row, and the backend it resolves to."""

from __future__ import annotations

import dataclasses
import uuid  # noqa: TC003 RunSpec is a dataclass, its hints resolve at runtime
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import ComputeBackendRow, Project, Run, RunTransfer
from pypsa_app.backend.services.runs.compute.resolve import resolve_backend
from pypsa_app.backend.workdir.history import history_ref
from pypsa_app.backend.workdir.paths import project_dir, run_config_path
from pypsa_app.backend.workflows.profile import retrieved_rows

if TYPE_CHECKING:
    from pathlib import Path

    from pypsa_app.backend.services.runs.compute import ComputeBackend
    from pypsa_app.backend.services.runs.console import ConsoleTail
    from runner import Stream, TailResponse


class RunNotFoundError(RuntimeError):
    """There is no runnable row (or backend, or project) behind this job."""


@dataclass(frozen=True)
class RunSpec:
    """Everything the run needs off the run row.

    It is read once so no session stays open for the length of the run.
    """

    run_id: uuid.UUID
    project_id: uuid.UUID
    # Credited with a pending change nothing else explains.
    user_id: uuid.UUID | None
    backend_id: uuid.UUID
    backend_name: str
    # The checkout the run executes in, and whether it is the user's own
    # (registered) directory rather than an app-provisioned checkout.
    workdir: Path
    in_place: bool
    workflow_url: str
    configfile: str | None
    snakemake_args: list[str] | None
    # Workflow-declared cache patterns the backend's push must not delete.
    keep: list[str]
    # The run's plaintext bearer token, None for a run without store writes.
    store_token: str | None = None
    # None for a row that has not launched, until the supervisor chooses.
    transfer: RunTransfer | None = None
    # The project's retrieved roots, whose files stay on the cluster.
    retrieved: list[str] = dataclasses.field(default_factory=list)
    # The ref holding the project's history in a registered folder, else HEAD does.
    history_ref: str | None = None


def _spec_from(run: Run) -> RunSpec:
    """Flatten a run and its project into the values the run works from."""
    project = run.project
    backend = run.backend
    if (
        run.backend_id is None
        or run.project_id is None
        or project is None
        or backend is None
    ):
        msg = f"run {run.id} has no backend or project to execute in"
        raise RunNotFoundError(msg)
    in_place = project.path is not None
    return RunSpec(
        run_id=run.id,
        project_id=project.id,
        user_id=run.user_id,
        backend_id=run.backend_id,
        backend_name=backend.name,
        workdir=project_dir(project),
        in_place=in_place,
        workflow_url=run.workflow,
        # A run with a config reads the copy in its own folder.
        configfile=run_config_path(run.id)
        if run.config_snapshot is not None
        else run.configfile,
        snakemake_args=run.snakemake_args,
        keep=run.keep or [],
        retrieved=list(retrieved_rows(project)),
        history_ref=history_ref(project),
        transfer=run.transfer,
    )


def follow_folder(spec: RunSpec) -> RunSpec:
    """Return `spec` at the project's current folder, which the user may move.

    Only a sent folder can move under a run. The path names the run's copy on the
    cluster, and another project registered at the old one would lend its own.
    """
    if spec.transfer is not RunTransfer.RSYNC:
        return spec
    with new_session() as db:
        project = db.get(Project, spec.project_id)
        if project is None:
            return spec
        return dataclasses.replace(spec, workdir=project_dir(project))


def _resolve_backend(backend_id: uuid.UUID) -> ComputeBackend:
    """Return the compute backend for a run's backend row, built from it directly."""
    with new_session() as db:
        backend = db.get(ComputeBackendRow, backend_id)
    if backend is None:
        msg = f"backend {backend_id} no longer exists"
        raise RunNotFoundError(msg)
    return resolve_backend(backend)


def _tail_of(backend: ComputeBackend, spec: RunSpec, stream: Stream) -> ConsoleTail:
    """Bind the backend's tail to this run and stream."""

    async def tail(offset: int, limit: int) -> TailResponse:
        return await backend.tail(
            str(spec.run_id), str(spec.workdir), stream, offset, limit
        )

    return tail
