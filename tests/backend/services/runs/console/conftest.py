"""Fixtures shared by the console package's tests."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.models import Project, Run, RunLogState, RunStatus
from pypsa_app.backend.models.base import utcnow
from pypsa_app.backend.services.runs import console
from tests.support.hubstore import hub_bucket
from tests.support.log_segments import segment_rows
from tests.support.settings import settings_override

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.bucket.client import Bucket


@pytest.fixture(autouse=True)
def _data_dir(tmp_path: Path) -> None:
    settings_override(app={"data_dir": str(tmp_path)})


@pytest.fixture
def bucket(monkeypatch: pytest.MonkeyPatch) -> Iterator[Bucket]:
    yield from hub_bucket(monkeypatch)


@pytest.fixture
def make_run(db: Session) -> Callable[..., Run]:
    """Commit a run in its own project, `age` old and started unless told not to."""

    def make(
        *,
        status: RunStatus = RunStatus.COMPLETED,
        started: bool = True,
        age: timedelta = timedelta(0),
        state: RunLogState | None = None,
        log_hash: str | None = None,
    ) -> Run:
        project = Project(name=f"p-{uuid.uuid4().hex[:6]}")
        db.add(project)
        db.flush()
        now = utcnow()
        run = Run(
            id=uuid.uuid4(),
            project_id=project.id,
            workflow="x",
            status=status,
            started_at=now - age if started else None,
            completed_at=now - age if status is RunStatus.COMPLETED else None,
            log_state=state,
            log_hash=log_hash,
        )
        db.add(run)
        db.commit()
        return run

    return make


@pytest.fixture
def segmented(db: Session) -> Callable[..., list[str]]:
    """Cut one segment per part, drop the local file, return the segment digests."""

    def cut(run: Run, *parts: str, unlink: bool = True) -> list[str]:
        for part in parts:
            console.append(run.id, part)
            console.flush_segment(run.id)
        if unlink:
            console.local_path(run.id).unlink()
        return [r.digest for r in segment_rows(db, run.id)]

    return cut
