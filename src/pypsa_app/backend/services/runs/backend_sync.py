"""Sync the configured backends (the backends file and the local sentinel)
into `ComputeBackendRow`s.
"""

import logging
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend import jobs
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.models import BackendType, ComputeBackendRow, Run, RunStatus
from pypsa_app.backend.services.runs.backends_file import (
    BackendSpec,
    LocalBackendSpec,
    load_backends_file,
)
from pypsa_app.backend.services.runs.callback import PendingCallback
from pypsa_app.backend.services.runs.status import (
    REASON_LOCAL_BACKEND_OFF,
    transition,
)
from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)

# Local mode's single backend row, built in-process by `compute_backend_for`.
LOCAL_BACKEND_NAME = "local"


def sync_backends(db: Session, specs: Sequence[BackendSpec]) -> list[ComputeBackendRow]:
    """Upsert ``specs`` into the DB by name. Commits, returns every row.

    A row whose name is absent from ``specs`` flips inactive instead of being
    deleted, so a run that still points at it keeps a display name. The return
    includes inactive rows.
    """
    remaining = {spec.name: spec for spec in specs}
    for backend in db.scalars(select(ComputeBackendRow)).all():
        spec = remaining.pop(backend.name, None)
        if spec is None:
            backend.is_active = False
            continue
        backend.type = BackendType(spec.type)
        backend.is_active = True
        backend.is_default = getattr(spec, "default", False)

    for spec in remaining.values():
        db.add(
            ComputeBackendRow(
                name=spec.name,
                type=BackendType(spec.type),
                is_active=True,
                is_default=getattr(spec, "default", False),
            )
        )

    db.commit()
    return list(db.scalars(select(ComputeBackendRow)).all())


def load_configured_backends(db: Session) -> list[ComputeBackendRow]:
    """Sync the configured backends into the DB and return every row.

    Shared by boot, the worker and the chat registration. Loads no instances:
    `compute_backend_for` builds one per call from the row.
    """
    if settings.backends_file and not settings.backends_file_path.exists():
        msg = f"BACKENDS_FILE={settings.backends_file} does not exist"
        raise UnavailableError(msg)
    specs: list[BackendSpec] = list(load_backends_file(settings.backends_file_path))
    if settings.local_backend_enabled:
        specs.insert(0, LocalBackendSpec())
    return sync_backends(db, specs)


def fail_orphaned_local_runs(db: Session) -> list[PendingCallback]:
    """Fail QUEUED and RUNNING runs on an inactive local backend row and return their
    callbacks to send after commit. Commits.

    Such a run was left behind when RUNS_LOCAL_ENABLED went off, and no worker
    will settle it. Each gets a `stop` job in the same transaction, which retries the
    cancel and records the final usage sample. A QUEUED run may have a job too: its
    worker died between creating the job and recording RUNNING.
    """
    orphans = db.execute(
        select(Run.id)
        .join(ComputeBackendRow, Run.backend_id == ComputeBackendRow.id)
        .where(
            ComputeBackendRow.type == BackendType.LOCAL,
            ComputeBackendRow.is_active.is_(False),
            Run.status.in_((RunStatus.QUEUED, RunStatus.RUNNING)),
        )
    ).all()
    callbacks: list[PendingCallback] = []
    failed = 0
    for (run_id,) in orphans:
        won = transition(db, run_id, RunStatus.FAILED, reason=REASON_LOCAL_BACKEND_OFF)
        if won is None:
            continue
        failed += 1
        if won.callback is not None:
            callbacks.append(won.callback)
        # Without an exec host no stop could land, the job would retry forever.
        if settings.exec_active:
            jobs.enqueue(db, "stop", run_id, group_key=f"run:{run_id}")
    db.commit()
    if failed and not settings.exec_active:
        logger.warning(
            "No exec host to stop %d failed local run(s) on, EXEC_RUNTIME=disabled",
            failed,
        )
    if orphans:
        logger.info(
            "Failed %d run(s) left on the turned-off local backend", len(orphans)
        )
    return callbacks


def is_local_backend(backend: ComputeBackendRow | None) -> bool:
    """True when ``backend`` is the local sentinel backend, never for a None backend
    (its row was deleted, SET NULL).
    """
    return backend is not None and backend.type == BackendType.LOCAL


__all__ = [
    "LOCAL_BACKEND_NAME",
    "fail_orphaned_local_runs",
    "is_local_backend",
    "load_configured_backends",
    "sync_backends",
]
