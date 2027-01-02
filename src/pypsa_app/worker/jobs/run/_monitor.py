"""Monitoring a run: polling its status and draining its console and events."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import Run
from pypsa_app.backend.services.runs import console
from pypsa_app.backend.services.runs.job_logs import enrich_failed_jobs
from pypsa_app.backend.services.runs.record import Applied, apply_events
from pypsa_app.backend.services.runs.status import (
    TERMINAL_STATUSES,
    apply_backend_status,
)
from pypsa_app.backend.settings import settings
from pypsa_app.worker.jobs._metering import _meter_tick, _MeterState
from pypsa_app.worker.jobs._runspec import (
    RunNotFoundError,
    RunSpec,
    _tail_of,
    follow_folder,
)
from pypsa_app.worker.jobs._stopping import (
    _cancel_and_stamp,
    _commit_stop,
    _read_stop_request,
    _StopRequest,
)
from pypsa_app.worker.jobs.run._outcome import (
    _BackendUnreachableError,
    _CancelledMaybeLiveError,
    _SettledElsewhereError,
)
from runner import MAX_JOB_ROWS, SCHEMA_VERSION, parse_events

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.runs.compute import ComputeBackend
    from pypsa_app.worker.timing import Timing
    from runner import JobStatusResponse, Stream

logger = logging.getLogger(__name__)


# Chunks one drain reads at most, 1 MiB, the next tick goes on.
_DRAIN_CHUNKS = 16

# Bytes of events read per run, past which telemetry is no longer read.
_EVENTS_LIMIT = 256 * 1024 * 1024


async def _drain(
    backend: ComputeBackend, spec: RunSpec, stream: Stream, offset: int
) -> console.Batch:
    """Drain one batch of `stream` from `offset`."""
    return await console.drain(
        _tail_of(backend, spec, stream), offset, max_chunks=_DRAIN_CHUNKS
    )


async def _drain_console(
    backend: ComputeBackend, spec: RunSpec, offset: int
) -> tuple[console.Batch, int]:
    """Append one batch of the console from `offset` to the local log, none once capped.

    Return the batch and the log's size.
    """
    if console.capped(spec.run_id):
        batch = console.Batch("", offset, ended=False, more=False)
        return batch, console.size(spec.run_id)
    batch = await _drain(backend, spec, "console", offset)
    if not (batch.text or batch.ended):
        return batch, console.size(spec.run_id)
    # The final batch marks the log whole, so the archiver skips the tail.
    size = console.append(
        spec.run_id,
        batch.text,
        offset=offset,
        cursor=batch.next_offset,
        complete=batch.ended,
    )
    return batch, size


async def _drain_events(
    backend: ComputeBackend, spec: RunSpec, offset: int
) -> console.Batch:
    """Drain one batch of events from `offset`, none once `_EVENTS_LIMIT` is read."""
    if offset >= _EVENTS_LIMIT:
        return console.Batch("", offset, ended=False, more=False)
    batch = await _drain(backend, spec, "events", offset)
    if batch.next_offset < _EVENTS_LIMIT:
        return batch
    logger.warning(
        "run %s reached the events limit of %d bytes; later events are not read",
        spec.run_id,
        _EVENTS_LIMIT,
    )
    return replace(batch, more=False)


@dataclass
class _Telemetry:
    """What the monitor knows of a run's events across its ticks."""

    seen: int = 0  # parsed events
    stopped: bool = False  # the header carried another schema version
    jobs_capped: bool = False

    async def apply(
        self,
        db: Session,
        run: Run,
        backend: ComputeBackend,
        spec: RunSpec,
        text: str,
        *,
        from_start: bool,
    ) -> None:
        """Apply a drained events chunk, logging once what the run ran into."""
        parsed, applied = await _apply_event_text(
            db, run, backend, spec, text, from_start=from_start
        )
        self.seen += parsed
        self.stopped = applied.schema_mismatch is not None
        if applied.jobs_capped and not self.jobs_capped:
            self.jobs_capped = True
            logger.warning(
                "run %s reached the limit of %d job rows; new jobs are dropped",
                spec.run_id,
                MAX_JOB_ROWS,
            )


async def _apply_event_text(
    db: Session,
    run: Run,
    backend: ComputeBackend,
    spec: RunSpec,
    text: str,
    *,
    from_start: bool,
) -> tuple[int, Applied]:
    """Apply a drained events chunk, returning the parsed count and what was applied.

    `from_start` says the chunk begins at offset 0 of the events file.
    """
    parsed = parse_events(text)
    applied = apply_events(
        db, run, parsed.events, dropped=parsed.dropped, from_start=from_start
    )
    kind = run.backend.type if run.backend is not None else None
    await enrich_failed_jobs(backend, str(spec.workdir), applied.failures, kind)
    if applied.schema_mismatch is not None:
        logger.warning(
            "run %s events carry schema version %d, this worker reads %d; "
            "telemetry stops",
            spec.run_id,
            applied.schema_mismatch,
            SCHEMA_VERSION,
        )
    return len(parsed.events), applied


CUT_TASK_PREFIX = "console-segment-cut-"


class _SegmentCutter:
    """Cuts the pending console tail into a segment off the monitor loop.

    A cut starts once the time or size threshold is reached and runs as a task the
    loop never awaits, so a hanging bucket delays no status poll or stop. No new cut
    starts while one runs. The local file stays the source of truth, so a failed cut
    is logged and retried once a threshold is reached again, the size one counting
    from the size the cut started at.
    """

    def __init__(self, spec: RunSpec, timing: Timing) -> None:
        self._spec = spec
        self._timing = timing
        self._end = 0
        self._last = timing.monotonic()
        self._started_at = 0  # local size when the running cut started
        self._task: asyncio.Task[int] | None = None

    def tick(self, size: int) -> None:
        """Collect a finished cut, then start one when a threshold is reached."""
        if self._task is not None:
            if not self._task.done():
                return
            self._collect()
        if (
            self._timing.monotonic() - self._last < settings.runs.log_segment_seconds
            and size - self._end < settings.runs.log_segment_bytes
        ):
            return
        self._started_at = size
        self._task = asyncio.create_task(
            asyncio.to_thread(console.flush_segment, self._spec.run_id),
            name=f"{CUT_TASK_PREFIX}{self._spec.run_id}",
        )

    async def settle(self) -> None:
        """Wait out a running cut, so finalize's own cut rarely races it.

        A cut past `segment_cut_timeout` is left running: one landing late is
        dropped by the segment end check, so finalize's cut cannot overlap it.
        """
        if self._task is None:
            return
        await asyncio.wait([self._task], timeout=self._timing.segment_cut_timeout)
        if self._task.done():
            self._collect()
            return
        logger.warning(
            "run %s console segment cut still running after %ss, not waiting",
            self._spec.run_id,
            self._timing.segment_cut_timeout,
        )
        self._task = None

    def _collect(self) -> None:
        task, self._task = self._task, None
        assert task is not None  # noqa: S101
        try:
            self._end = task.result()
        except Exception:
            logger.warning(
                "run %s console segment cut failed", self._spec.run_id, exc_info=True
            )
            self._end = self._started_at
        self._last = self._timing.monotonic()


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


@dataclass
class _Stop:
    """What the monitor knows of a requested stop across its ticks."""

    cancel_requested: bool = False
    confirmed: bool = False
    deadline: float | None = None
    # A flag set after a tick saw the job exited no longer counts.
    exit_seen: bool = False

    async def begin(
        self, spec: RunSpec, backend: ComputeBackend, timing: Timing, *, exited: bool
    ) -> None:
        """Start the deadline on the first call, cancelling a job not yet exited."""
        if self.deadline is not None:
            return
        if not exited:
            self.confirmed = await _cancel_and_stamp(spec, backend, timing)
        self.deadline = timing.monotonic() + timing.settled_exit_timeout

    async def ask(self, spec: RunSpec, backend: ComputeBackend, timing: Timing) -> None:
        """Ask a job the backend reports live to stop, until one cancel is confirmed.

        An earlier cancel may have been lost to an outage, so a late confirmation
        restarts the deadline.
        """
        if self.deadline is None:
            await self.begin(spec, backend, timing, exited=False)
        elif not self.confirmed:
            self.confirmed = await _cancel_and_stamp(spec, backend, timing)
            if self.confirmed:
                self.deadline = timing.monotonic() + timing.settled_exit_timeout

    def extend(self, timing: Timing) -> None:
        """Give a drain that advances the whole timeout again to ride out an outage."""
        if self.deadline is not None:
            self.deadline = timing.monotonic() + timing.settled_exit_timeout

    def expired(self, timing: Timing) -> bool:
        return self.deadline is not None and timing.monotonic() >= self.deadline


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

    Each tick persists at most one batch per stream. While an exited job has more
    to read, the next tick starts at once, until both streams are drained, past a
    requested stop's deadline too, which each such tick restarts. Events are read up
    to `_EVENTS_LIMIT` bytes, the console until its log is capped.

    A terminal row or a job row's cancel flag asks a job that has not exited to stop
    and gives it `timing.settled_exit_timeout` to exit. Both are read on every tick, a
    failed one included, but a cancel flag first set after a tick has seen the job
    exited leaves the outcome to the exit code and only bounds the wait in an outage.
    An unconfirmed cancel is resent on each good tick, and its confirmation restarts
    the timeout.

    An `UnavailableError` is retried in place, even once the job has exited, so the
    final drain is not dropped. Past `timing.max_monitor_errors` in a row it
    raises `_BackendUnreachableError`, unless the cancel flag was seen, as a cancelled
    run never ends as unreachable. Giving up before any status was read raises
    `_CancelledMaybeLiveError` or `_SettledElsewhereError`. The console drain is
    persisted before the events drain, so a transient events error never re-fetches it.
    An events header with another schema version stops the events drain for the rest of
    the run.

    A segment cut still running when the loop ends is waited out before returning.
    """
    cutter = _SegmentCutter(spec, timing)
    try:
        return await _poll(
            spec, backend, console_offset, events_offset, timing, meter, cutter
        )
    finally:
        await cutter.settle()


async def _final_status(
    spec: RunSpec,
    backend: ComputeBackend,
    timing: Timing,
    stop: _Stop,
    status: JobStatusResponse | None,
    errors: int,
    exc: UnavailableError,
) -> JobStatusResponse | None:
    """Return `status` if a tick that failed with `exc` ends the monitor, else None.

    Raises instead at the poll cap without a cancel, or with no status read yet.
    """
    request = _read_stop_request(spec.run_id)
    exited = status is not None and status.state == "exited"
    cancelled = request is _StopRequest.CANCELLED
    if cancelled and not stop.exit_seen:
        stop.cancel_requested = True
    stop.exit_seen = stop.exit_seen or exited
    # A late cancel leaves the outcome to the exit code but still ends the wait.
    if request is not None:
        await stop.begin(spec, backend, timing, exited=exited)
    capped = errors >= timing.max_monitor_errors
    if capped and not (stop.cancel_requested or cancelled):
        raise _BackendUnreachableError from exc
    if not capped and not stop.expired(timing):
        return None
    if status is None:
        if stop.cancel_requested:
            raise _CancelledMaybeLiveError from exc
        raise _SettledElsewhereError from exc
    return status


async def _poll(
    spec: RunSpec,
    backend: ComputeBackend,
    console_offset: int,
    events_offset: int,
    timing: Timing,
    meter: _MeterState,
    cutter: _SegmentCutter,
) -> MonitorResult:
    """Run `monitor`'s loop, starting a segment cut at the end of each tick."""
    consecutive_errors = 0
    telemetry = _Telemetry()
    stop = _Stop()
    status: JobStatusResponse | None = None
    while True:
        spec = follow_folder(spec)
        try:
            status = await backend.status(str(spec.run_id), str(spec.workdir))
            if status.state == "exited":
                # Stamped before the drains, so a drain retry never moves it later.
                _commit_stop(spec, timing)
            console_batch, size = await _drain_console(backend, spec, console_offset)
            console_offset = console_batch.next_offset
            from_start = events_offset == 0
            events = console.Batch("", events_offset, ended=False, more=False)
            if not telemetry.stopped:
                events = await _drain_events(backend, spec, events_offset)
                events_offset = events.next_offset
        except UnavailableError as exc:
            # Any other `DomainError` (`NotFoundError` included) propagates, only an
            # `UnavailableError` is retried in place.
            consecutive_errors += 1
            final_status = await _final_status(
                spec, backend, timing, stop, status, consecutive_errors, exc
            )
            if final_status is not None:
                return MonitorResult(
                    final_status,
                    telemetry.seen,
                    telemetry.stopped,
                    stop.cancel_requested,
                    stop.confirmed,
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
            if not stop.exit_seen:
                stop.cancel_requested = stop.cancel_requested or (
                    job is not None and job.cancel_requested
                )
            if events.text:
                await telemetry.apply(
                    db, run, backend, spec, events.text, from_start=from_start
                )
            apply_backend_status(db, run, status)
            await _meter_tick(
                db, run, backend, spec, timing, meter, exited=status.state == "exited"
            )
            db.commit()

        exited = status.state == "exited"
        stop.exit_seen = stop.exit_seen or exited
        if (settled_elsewhere or stop.cancel_requested) and not exited:
            await stop.ask(spec, backend, timing)
        backlog = exited and (console_batch.more or events.more)
        if (not exited and stop.expired(timing)) or (exited and not backlog):
            return MonitorResult(
                status,
                telemetry.seen,
                telemetry.stopped,
                stop.cancel_requested,
                stop.confirmed,
            )
        if backlog:
            stop.extend(timing)
            continue
        # Finalize cuts the rest of an exited or stopped job.
        cutter.tick(size)
        await timing.sleep(timing.monitor_interval)
