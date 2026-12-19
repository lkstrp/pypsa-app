"""The `archive_log` job: a settled run's console log archived once, or retried."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.jobs.queue import Outcome
from pypsa_app.backend.models import Run, RunLogState, RunStatus
from pypsa_app.backend.services.runs import console
from pypsa_app.backend.services.runs.status import ARCHIVE_LOG_DELAY
from pypsa_app.worker.jobs import archive_log as job
from pypsa_app.worker.timing import REAL
from runner import JobStatusResponse
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend
from tests.support.hubstore import hub_bucket
from tests.support.log_segments import segment_rows
from tests.worker.jobs.run.helpers import (
    _backend,
    _make_clone_dir,
    _project,
    _queued_run,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session

    from pypsa_app.backend.bucket import Bucket


@pytest.fixture
def bucket(monkeypatch: pytest.MonkeyPatch) -> Iterator[Bucket]:
    yield from hub_bucket(monkeypatch)


def _settled(db: Session) -> Run:
    project = _project(db)
    _make_clone_dir(project)
    run = _queued_run(db, project, _backend(db))
    db.commit()
    from pypsa_app.backend.services.runs.status import transition

    assert transition(db, run.id, RunStatus.COMPLETED) is not None
    db.commit()
    return run


def _exited(console_text: str) -> FakeComputeBackend:
    """A fake backend whose job has exited, so its tail reports `exited`."""
    fake = FakeComputeBackend(
        statuses=[JobStatusResponse(job_id="job", state="exited", exit_code=0)],
        console=[console_text],
    )
    asyncio.run(fake.status("job", "workdir"))
    return fake


def _open(run: Run) -> bool:
    with new_session() as peek:
        return queue.open_job(peek, "archive_log", run.id) is not None


def _state(db: Session, run: Run) -> Run:
    db.expire_all()
    return db.get_one(Run, run.id)


def test_the_delay_outlasts_the_monitors_grace_and_kill(db: Session) -> None:
    assert REAL.done_grace + REAL.kill_after < ARCHIVE_LOG_DELAY.total_seconds()


def test_the_job_archives_the_console_and_closes_its_row(
    db: Session, bucket: Bucket
) -> None:
    run = _settled(db)
    install_fake_backend(_exited("hello\n"))

    assert job.entry(run.id) == Outcome.SETTLED

    row = _state(db, run)
    assert row.log_state is RunLogState.ARCHIVED
    assert row.log_hash is not None
    assert bucket.head_blob(row.log_hash) == len(b"hello\n")
    assert not _open(run)


def test_a_second_run_is_a_no_op(db: Session, bucket: Bucket) -> None:
    run = _settled(db)
    install_fake_backend(_exited("hello\n"))
    assert job.entry(run.id) == Outcome.SETTLED
    digest = _state(db, run).log_hash

    assert job.entry(run.id) == Outcome.SETTLED

    row = _state(db, run)
    assert (row.log_state, row.log_hash) == (RunLogState.ARCHIVED, digest)


def test_an_unavailable_backend_inside_the_window_fails_and_keeps_the_row(
    db: Session, bucket: Bucket
) -> None:
    run = _settled(db)
    fake = FakeComputeBackend()

    async def tail(*_a: object, **_k: object) -> None:
        msg = "exec host unreachable"
        raise UnavailableError(msg)

    fake.tail = tail
    install_fake_backend(fake)

    assert job.entry(run.id) == Outcome.FAILED

    assert _open(run)
    assert _state(db, run).log_state is RunLogState.ARCHIVING


def test_a_gone_run_closes_the_row(db: Session) -> None:
    run = _settled(db)
    run_id = run.id
    with new_session() as other:
        other.delete(other.get_one(Run, run_id))
        other.commit()

    assert job.entry(run_id) == Outcome.SETTLED


def test_the_job_compacts_segments_when_the_local_file_is_gone(
    db: Session, bucket: Bucket
) -> None:
    run = _settled(db)
    with new_session() as other:
        other.get_one(Run, run.id).log_state = RunLogState.LIVE
        other.commit()
    console.append(run.id, "hello\n")
    console.flush_segment(run.id)
    console.local_path(run.id).unlink()
    # The fake ignores the drain offset, so it holds only the bytes past the segment.
    install_fake_backend(_exited("world\n"))

    assert job.entry(run.id) == Outcome.SETTLED

    row = _state(db, run)
    assert row.log_state is RunLogState.ARCHIVED
    assert b"".join(bucket.iter_blob(row.log_hash)) == b"hello\nworld\n"
    assert segment_rows(db, run.id) == []


def test_a_retry_after_the_claim_drops_the_leftover_local_file(
    db: Session, bucket: Bucket
) -> None:
    run = _settled(db)
    install_fake_backend(_exited("hello\n"))
    assert job.entry(run.id) == Outcome.SETTLED
    # A child that died between the claim and the delete left the file behind.
    console.append(run.id, "hello\n")

    assert job.entry(run.id) == Outcome.SETTLED

    assert not console.local_path(run.id).exists()
