"""Sync the configured backends into `ComputeBackendRow`s.

The backends are the backends file and the local sentinel.
"""

import logging
import uuid
from collections.abc import Sequence
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.models import ComputeBackendRow, Run, RunStatus
from pypsa_app.backend.services.runs.backends_file import load_backends_file
from pypsa_app.backend.services.runs.compute.kinds.base import BackendSpec
from pypsa_app.backend.services.runs.compute.kinds.local import RESERVED_LOCAL_NAME
from pypsa_app.backend.services.runs.compute.kinds.registry import (
    kind_for,
    kinds,
    require_kind,
)
from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)

# The reserved name of the local sentinel backend.
LOCAL_BACKEND_NAME = RESERVED_LOCAL_NAME


def sync_backends(db: Session, specs: Sequence[BackendSpec]) -> list[ComputeBackendRow]:
    """Upsert ``specs`` into the DB by name. Commits, returns every row.

    A row whose name is absent from ``specs`` flips inactive instead of being
    deleted, so a run that still points at it keeps a display name. The return
    includes inactive rows.

    With accounts on, a new row from the backends file starts restricted. An
    existing row keeps its flag and its list, so a renamed entry is a new, closed row.
    """
    remaining = {spec.name: spec for spec in specs}
    for backend in db.scalars(select(ComputeBackendRow)).all():
        spec = remaining.pop(backend.name, None)
        if spec is None:
            if backend.is_active and (backend.restricted or backend.allowlist_users):
                logger.warning(
                    "Backend %s is no longer configured. Its access settings stay with "
                    "that name and do not carry over to a new one",
                    backend.name,
                )
            backend.is_active = False
            continue
        backend.type = require_kind(spec.type).name
        backend.is_active = True
        backend.is_default = getattr(spec, "default", False)

    for spec in remaining.values():
        kind = require_kind(spec.type)
        db.add(
            ComputeBackendRow(
                name=spec.name,
                type=kind.name,
                is_active=True,
                is_default=getattr(spec, "default", False),
                restricted=settings.auth_enabled and kind.caps.file_configured,
            )
        )

    db.commit()
    return list(db.scalars(select(ComputeBackendRow)).all())


def load_configured_backends(db: Session) -> list[ComputeBackendRow]:
    """Sync the configured backends into the DB and return every row.

    Shared by boot, the worker and the chat registration. Loads no instances:
    `compute_backend_for` builds one per call from the row.
    """
    if settings.runs.backends_file and not settings.backends_file_path.exists():
        msg = (
            f"PYPSA_APP_RUNS_BACKENDS_FILE={settings.runs.backends_file} does not exist"
        )
        raise UnavailableError(msg)
    specs: list[BackendSpec] = list(load_backends_file(settings.backends_file_path))
    builtin = (kind.builtin_spec() for kind in kinds.current().values())
    specs = [spec for spec in builtin if spec is not None] + specs
    return sync_backends(db, specs)


class OrphanedRuns(NamedTuple):
    """What `fail_orphaned_runs` leaves for the caller to stop after commit."""

    # Every settled run, a QUEUED one may have a job if its worker died early.
    stop_ids: list[uuid.UUID]


def fail_orphaned_runs(db: Session) -> OrphanedRuns:
    """Hand QUEUED and RUNNING runs on an inactive row to its kind's `on_orphan`.

    Commits. A row of an unregistered kind is skipped.
    """
    orphans = db.execute(
        select(Run.id, ComputeBackendRow.type, ComputeBackendRow.name)
        .join(ComputeBackendRow, Run.backend_id == ComputeBackendRow.id)
        .where(
            ComputeBackendRow.is_active.is_(False),
            Run.status.in_((RunStatus.QUEUED, RunStatus.RUNNING)),
        )
    ).all()
    outcome = OrphanedRuns(stop_ids=[])
    for run_id, kind_name, backend_name in orphans:
        kind = kind_for(kind_name)
        if kind is None:
            logger.warning(
                "Run %s is left on backend %s of unregistered kind %s",
                run_id,
                backend_name,
                kind_name,
            )
            continue
        run = db.get(Run, run_id)
        won = run is not None and kind.on_orphan(db, run)
        if not won:
            continue
        outcome.stop_ids.append(run_id)
    db.commit()
    if outcome.stop_ids:
        logger.info(
            "Settled %d run(s) left on a turned-off backend", len(outcome.stop_ids)
        )
    return outcome


__all__ = [
    "LOCAL_BACKEND_NAME",
    "OrphanedRuns",
    "fail_orphaned_runs",
    "load_configured_backends",
    "sync_backends",
]
