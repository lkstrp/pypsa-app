"""Run job adoption: resuming a run whose original worker died."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.models import (
    Run,
    RunStatus,
)
from pypsa_app.backend.services.runs import console
from pypsa_app.backend.services.runs.status import (
    REASON_ADOPTION_FAILED,
)
from runner._models import JobStatusResponse
from tests.support.events import (
    jsonl,
    progress,
)
from tests.support.fakes.compute import (
    FakeComputeBackend,
    install_fake_backend,
)
from tests.support.settings import settings_override

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


from tests.worker.jobs.run.helpers import (
    RunWorld,
    _adopt,
    _CancelsThenReports,
    _running_run,
)

# --- adoption: resuming a run whose original worker died ------------------------


async def test_adoption_of_live_job_resumes_console_from_log_size_and_events_from_zero(
    db: Session, monkeypatch: pytest.MonkeyPatch, run_world: RunWorld
) -> None:
    project, backend_row = run_world
    run = _running_run(db, project, backend_row)
    already_copied = "already-copied\n"
    console.append(run.id, already_copied)
    fake = FakeComputeBackend(
        statuses=[
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="exited", exit_code=0),
        ],
        console=["fresh-tail\n", ""],
        events=[jsonl(progress(1, 1)), ""],
    )
    install_fake_backend(fake)

    await _adopt(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    assert row.exit_code == 0

    # The console copy resumes where the app-side log ends; the event log
    # replays in full from 0.
    console_offsets = [
        offset for stream, offset in fake.tail_calls if stream == "console"
    ]
    events_offsets = [
        offset for stream, offset in fake.tail_calls if stream == "events"
    ]
    assert console_offsets[0] == len(already_copied.encode())
    assert events_offsets[0] == 0

    log_text = console.tail(run.id, 1 << 20)
    assert log_text == "already-copied\nfresh-tail\n"
    assert fake.created == []


async def test_adoption_replaying_the_events_keeps_the_dropped_count(
    db: Session, run_world: RunWorld
) -> None:
    project, backend_row = run_world
    run = _running_run(db, project, backend_row)
    run.telemetry_dropped = 2
    db.commit()
    install_fake_backend(
        FakeComputeBackend(
            statuses=[
                JobStatusResponse(job_id="x", state="running"),
                JobStatusResponse(job_id="x", state="exited", exit_code=0),
            ],
            events=["not json\n" + jsonl(progress(0, 1)), "not json\n", ""],
        )
    )

    await _adopt(run)

    db.expire_all()
    assert db.get(Run, run.id).telemetry_dropped == 2


async def test_adoption_whose_status_poll_raises_settles_failed_and_cancels_the_job(
    db: Session, monkeypatch: pytest.MonkeyPatch, run_world: RunWorld
) -> None:
    project, backend_row = run_world
    run = _running_run(db, project, backend_row)
    fake = FakeComputeBackend([RuntimeError("status poll broke")])
    install_fake_backend(fake)

    with pytest.raises(RuntimeError, match="status poll broke") as info:
        await _adopt(run)

    # WorkflowFailedError is a RuntimeError too, so pin the original propagating.
    assert type(info.value) is RuntimeError
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.status_reason == REASON_ADOPTION_FAILED
    assert row.completed_at is not None
    assert fake.cancelled == [str(run.id)]


async def test_adoption_of_a_cancelled_local_run_in_server_mode_stops_the_job_once(
    db: Session, monkeypatch: pytest.MonkeyPatch, run_world: RunWorld
) -> None:
    """In server mode the API skips the local sentinel's stop, so the run's monitor is
    the only thing that ends the job.
    """
    settings_override(mode="server")
    project, backend_row = run_world
    backend_row.type = "local"
    db.commit()
    run = _running_run(db, project, backend_row)
    fake = _CancelsThenReports(
        [
            JobStatusResponse(job_id="x", state="running"),
            JobStatusResponse(job_id="x", state="exited", exit_code=143),
        ],
        run.id,
    )
    install_fake_backend(fake)

    await _adopt(run)

    assert fake.cancelled == [str(run.id)]
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.CANCELLED
