"""Which run wrote a network file, read from the runs' jobs."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from pypsa_app.backend.models import RunJobStatus, RunStatus, User
from pypsa_app.backend.services.networks.producers import producing_runs
from pypsa_app.backend.workdir.networks import ScannedSource
from pypsa_app.backend.workdir.paths import project_dir
from tests.support.agent_monitors import add_job, add_run
from tests.support.users import add_project

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, Run

NOW = datetime(2026, 3, 1, 12, tzinfo=UTC)
HOUR = timedelta(hours=1)


@pytest.fixture
def project(db: Session) -> Project:
    return add_project(db, db.scalar(select(User).where(User.username == "system")))


def source(path: str = "a/net.nc", written: datetime = NOW) -> ScannedSource:
    mtime_ns = int(written.timestamp()) * 1_000_000_000
    return ScannedSource(path, 1, mtime_ns, path.removesuffix(".nc") + ".record")


def run_writing(
    db: Session,
    project: Project,
    *outputs: str,
    started: datetime | None = NOW - HOUR,
    completed: datetime | None = NOW + HOUR,
    status: RunJobStatus = RunJobStatus.COMPLETED,
) -> Run:
    run = add_run(
        db,
        project=project,
        status=RunStatus.RUNNING if completed is None else RunStatus.COMPLETED,
        started_at=started and started.replace(tzinfo=None),
        completed_at=completed and completed.replace(tzinfo=None),
    )
    # The server default is too coarse to order runs made in one test.
    run.created_at = (started or NOW).replace(tzinfo=None)
    add_job(db, run, *outputs, status=status)
    return run


def produced(db: Session, project: Project, *paths: str) -> dict[str, uuid.UUID]:
    return producing_runs(db, project, [source(p) for p in paths])


def test_the_newest_run_that_wrote_a_path_wins(db, project) -> None:
    newer = run_writing(db, project, "a/net.nc", started=NOW - HOUR)
    older = run_writing(db, project, "a/net.nc", "b.nc", started=NOW - 2 * HOUR)

    assert produced(db, project, "a/net.nc", "b.nc", "c.nc") == {
        "a/net.nc": newer.id,
        "b.nc": older.id,
    }


@pytest.mark.parametrize("written", [NOW - 2 * HOUR, NOW + 2 * HOUR])
def test_a_file_written_outside_the_run_has_none(db, project, written) -> None:
    run_writing(db, project, "a/net.nc")

    assert producing_runs(db, project, [source(written=written)]) == {}


def test_a_live_run_is_open_ended(db, project) -> None:
    run = run_writing(db, project, "a/net.nc", completed=None)

    assert producing_runs(db, project, [source(written=NOW + 5 * HOUR)]) == {
        "a/net.nc": run.id
    }


@pytest.mark.parametrize(
    "job", [{"status": RunJobStatus.FAILED}, {"started": None}], ids=["job", "run"]
)
def test_only_a_completed_job_of_a_started_run_counts(db, project, job) -> None:
    run_writing(db, project, "a/net.nc", **job)

    assert produced(db, project, "a/net.nc") == {}


def test_outputs_are_normalized(db, project) -> None:
    root = project_dir(project).as_posix()
    run = run_writing(db, project, f"{root}/abs.nc", "./a//dot.nc", "/elsewhere/x.nc")

    assert produced(db, project, "abs.nc", "a/dot.nc", "x.nc") == {
        "abs.nc": run.id,
        "a/dot.nc": run.id,
    }


def test_a_run_of_another_project_does_not_count(db, project) -> None:
    other = add_project(db, db.scalar(select(User).where(User.username == "system")))
    run_writing(db, other, "a/net.nc")

    assert produced(db, project, "a/net.nc") == {}


def test_no_sources_asks_nothing(project) -> None:
    assert producing_runs(None, project, []) == {}


def test_a_store_link_counts_by_its_own_time(db, project) -> None:
    run = run_writing(db, project, "a/net.nc")
    # A fetched blob is stamped with an old mtime, the link keeps the file's.
    linked = replace(source(written=NOW - 1000 * HOUR), link_mtime_ns=source().mtime_ns)

    assert producing_runs(db, project, [linked]) == {"a/net.nc": run.id}
