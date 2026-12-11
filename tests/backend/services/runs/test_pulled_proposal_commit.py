"""`_commit_pulled` commits a pulled proposal to the run's own project."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import (
    Project,
    RunStatus,
    StoreSnapshot,
    StoreSnapshotEntry,
)
from pypsa_app.backend.services.runs.compute import adapter
from runner.transports.slurm_ssh import PulledProposal
from tests.support.agent_monitors import add_run

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def _document(project_id: uuid.UUID, run_id: uuid.UUID) -> dict:
    return {
        "project_id": str(project_id),
        "base_version": 0,
        "bundle_hash": None,
        "refs_digest": None,
        "origin_url": None,
        "pinned_ref": None,
        "run_id": str(run_id),
        "files": [],
        "entries": [
            {
                "path": "results/diagnostics",
                "kind": "dir",
                "target": None,
                "mtime_ns": None,
                "mode": None,
            }
        ],
    }


@pytest.fixture
def project(engine_db: Session) -> Project:
    p = Project(name=f"p-{uuid.uuid4().hex[:8]}", workflow_sha="sha1")
    engine_db.add(p)
    engine_db.commit()
    return p


def _committed_entries(db: Session, project: Project) -> list[str]:
    return list(
        db.scalars(
            sa.select(StoreSnapshotEntry.path)
            .join(StoreSnapshot, StoreSnapshot.id == StoreSnapshotEntry.snapshot_id)
            .where(StoreSnapshot.project_id == project.id)
        )
    )


def test_commit_pulled_forwards_entries(engine_db: Session, project: Project) -> None:
    run = add_run(engine_db, project=project, status=RunStatus.RUNNING, exit_code=None)

    adapter._commit_pulled(
        str(run.id),
        PulledProposal(document=_document(project.id, run.id), site_held={}),
    )

    assert _committed_entries(engine_db, project) == ["results/diagnostics"]


def test_a_document_naming_another_project_commits_nothing(
    engine_db: Session, project: Project
) -> None:
    run = add_run(engine_db, project=project, status=RunStatus.RUNNING, exit_code=None)
    document = _document(uuid.uuid4(), run.id)

    with pytest.raises(UnprocessableError):
        adapter._commit_pulled(
            str(run.id), PulledProposal(document=document, site_held={})
        )

    assert engine_db.scalar(sa.select(sa.func.count()).select_from(StoreSnapshot)) == 0
