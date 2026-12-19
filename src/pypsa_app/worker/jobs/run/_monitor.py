"""Monitoring a run: polling its status and draining its console and events."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import Run
from pypsa_app.backend.services.runs import console
from pypsa_app.backend.services.runs.job_logs import enrich_failed_jobs
from pypsa_app.backend.services.runs.record import apply_events
from pypsa_app.backend.services.runs.status import (
    TERMINAL_STATUSES,
    apply_backend_status,
)
from pypsa_app.worker.jobs._metering import _meter_tick, _MeterState
from pypsa_app.worker.jobs._runspec import RunNotFoundError, RunSpec, _tail_of
from pypsa_app.worker.jobs._stopping import _cancel_and_stamp, _commit_stop
from pypsa_app.worker.jobs.run._outcome import _BackendUnreachableError
from runner import SCHEMA_VERSION, parse_events

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.runs.compute import ComputeBackend
    from pypsa_app.worker.timing import Timing
    from runner import JobStatusResponse, Stream

logger = logging.getLogger(__name__)


# Chunks one drain of a running job reads at most, 1 MiB; the next tick goes on.
_LIVE_DRAIN_CHUNKS = 16


async def _drain(
    backend: ComputeBackend, spec: RunSpec, stream: Stream, offset: int
) -> tuple[str, int, bool]:
    """Drain `stream` from `offset`, a running job at most `_LIVE_DRAIN_CHUNKS`."""
    return await console.drain(
        _tail_of(backend, spec, stream), offset, live_chunks=_LIVE_DRAIN_CHUNKS
    )


async def _apply_event_text(
    db: Session, run: Run, backend: ComputeBackend, spec: RunSpec, text: str
) -> tuple[int, bool]:
    """Apply a drained events chunk, returning (parsed count, schema mismatch)."""
    events = parse_events(text)
    applied = apply_events(db, run, events)
    kind = run.backend.type if run.backend is not None else None
    await enrich_failed_jobs(backend, str(spec.workdir), applied.failures, kind)
    if applied.schema_mismatch is None:
        return len(events), False
    logger.warning(
        "run %s events carry schema version %d, this worker reads %d; telemetry stops",
        spec.run_id,
        applied.schema_mismatch,
        SCHEMA_VERSION,
    )
    return len(events), True


@dataclass(frozen=True)
class MonitorResult:
    """What `monitor` hands back: the job's final status and its event count."""

    status: JobStatusResponse
    events_seen: int  # parsed events across every tick of this monitor
    schema_mismatch: bool = False  # the header carried another schema version
    cancel_requested: bool = False  # the job row carried the cancel flag
    stop_confirmed: bool = False  # a cancel came back, so the job is terminal

    @property
    def needs_stop(self) -> bool:
        """Neither the exit nor a cancel confirmed the job down."""
        return self.status.state != "exited" and not self.stop_confirmed


async def monitor(
    spec: RunSpec,
    backend: ComputeBackend,
    console_offset: int = 0,
    events_offset: int = 0,
    *,
    timing: Timing,
    meter: _MeterState,
) -> MonitorResult:
    """Poll the job to completion, tailing console and events, never writing a terminal.

    Offsets are 0 for a fresh launch, and for an adopted run the app-side log's
    backend cursor (console) plus 0 (events), the event log replaying onto
    idempotent upserts.

    A terminal row or a job row's cancel flag asks a job that has not exited to stop
    once and gives it `timing.settled_exit_timeout` to exit.

    An `UnavailableError` is retried in place, even once the job has exited, so the
    final drain is not dropped. Past `timing.max_monitor_errors` in a row it
    raises `_BackendUnreachableError`. The console drain is persisted before the events
    drain, so a transient events error never re-fetches it. An events header with
    another schema version stops the events drain for the rest of the run.
    """
    consecutive_errors = 0
    events_seen = 0
    events_stopped = False
    cancel_requested = False
    stop_confirmed = False
    stop_deadline: float | None = None
    while True:
        try:
            status = await backend.status(str(spec.run_id), str(spec.workdir))
            if status.state == "exited":
                # Stamped before the drains, so a drain retry never moves it later.
                _commit_stop(spec, timing)
            console_text, console_offset, console_ended = await _drain(
                backend, spec, "console", console_offset
            )
            if console_text or console_ended:
                # The final drain marks the log whole, so the archiver skips the tail.
                console.append(
                    spec.run_id,
                    console_text,
                    cursor=console_offset,
                    complete=console_ended,
                )
            events_text = ""
            if not events_stopped:
                events_text, events_offset, _ = await _drain(
                    backend, spec, "events", events_offset
                )
        except UnavailableError as exc:
            # Any other `DomainError` (`NotFoundError` included) propagates, only an
            # `UnavailableError` is retried in place.
            consecutive_errors += 1
            if consecutive_errors >= timing.max_monitor_errors:
                raise _BackendUnreachableError from exc
            if stop_deadline is not None and timing.monotonic() >= stop_deadline:
                return MonitorResult(
                    status,
                    events_seen,
                    events_stopped,
                    cancel_requested,
                    stop_confirmed,
                )
            await timing.sleep(timing.monitor_interval)
            continue

        consecutive_errors = 0
        with new_session() as db:
            run = db.get(Run, spec.run_id)
            if run is None:
                msg = f"run {spec.run_id} vanished mid-monitor"
                raise RunNotFoundError(msg)
            # Only `finalize` writes a terminal, so one here was settled elsewhere.
            settled_elsewhere = run.status in TERMINAL_STATUSES
            job = queue.open_job(db, "run", spec.run_id)
            cancel_requested = cancel_requested or (
                job is not None and job.cancel_requested
            )
            if events_text:
                parsed, mismatch = await _apply_event_text(
                    db, run, backend, spec, events_text
                )
                events_seen += parsed
                events_stopped = events_stopped or mismatch
            apply_backend_status(db, run, status)
            await _meter_tick(
                db, run, backend, spec, timing, meter, exited=status.state == "exited"
            )
            db.commit()

        if (
            (settled_elsewhere or cancel_requested)
            and status.state != "exited"
            and stop_deadline is None
        ):
            stop_confirmed = await _cancel_and_stamp(spec, backend, timing)
            stop_deadline = timing.monotonic() + timing.settled_exit_timeout
        if status.state == "exited":
            return MonitorResult(
                status, events_seen, events_stopped, cancel_requested, stop_confirmed
            )
        if stop_deadline is not None and timing.monotonic() >= stop_deadline:
            return MonitorResult(
                status, events_seen, events_stopped, cancel_requested, stop_confirmed
            )
        await timing.sleep(timing.monitor_interval)
