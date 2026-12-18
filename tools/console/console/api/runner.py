"""Batch runner: queues batches, runs one subprocess at a time, records its end.

The start of a batch is the `Starter` port; tests replace it with a fake so no
subprocess runs. The queue is in-memory, the `batches` state column is what a
restart recovers from.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import logging
import sys
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Protocol

import httpx

from console.api.scheduler import batch_id, is_due, trials_for, unchanged
from console.client import AppError
from console.evals.pins import target_pins
from console.evals.report import BatchManifest
from console.store.batches import BatchRequest

if TYPE_CHECKING:
    from collections.abc import Callable

    from console.client import AppClient
    from console.config import ConsoleConfig
    from console.store.batches import BatchRecord, BatchState, BatchStore
    from console.store.schedules import Schedule, ScheduleStore, Settings

logger = logging.getLogger(__name__)

_TAIL_LINES = 40
_CHUNK_BYTES = 65536
_TICK_SECONDS = 60.0
_FLUSH_SECONDS = 5.0
_UNCHANGED = "nothing changed"


class BatchProcess(Protocol):
    async def wait(self) -> int: ...

    def terminate(self) -> None: ...

    def stderr_tail(self) -> str: ...


class Starter(Protocol):
    async def start(self, batch: str) -> BatchProcess: ...


async def drain_lines(
    stream: asyncio.StreamReader, lines: collections.deque[str]
) -> None:
    """Feed `lines` from `stream` in chunks, so no line length can stall the pipe."""
    pending = b""
    while chunk := await stream.read(_CHUNK_BYTES):
        *complete, pending = (pending + chunk).split(b"\n")
        for line in complete:
            lines.append(line.decode(errors="replace"))
    if pending:
        lines.append(pending.decode(errors="replace"))


class _Subprocess:
    def __init__(self, proc: asyncio.subprocess.Process) -> None:
        self._proc = proc
        self._lines: collections.deque[str] = collections.deque(maxlen=_TAIL_LINES)
        self._reader = asyncio.create_task(self._read())

    async def _read(self) -> None:
        stream = self._proc.stdout
        if stream is None:
            return
        await drain_lines(stream, self._lines)

    async def wait(self) -> int:
        code = await self._proc.wait()
        await self._reader
        return code

    def terminate(self) -> None:
        with contextlib.suppress(ProcessLookupError):
            self._proc.terminate()

    def stderr_tail(self) -> str:
        return "\n".join(self._lines)


class SubprocessStarter:
    """Runs the batch worker in a child process with this process's environment."""

    async def start(self, batch: str) -> BatchProcess:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "console.evals.worker",
            batch,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        return _Subprocess(proc)


def _placeholder(batch: str, at: datetime, *, aa: bool = False) -> str:
    """Return the manifest a queued batch carries.

    It is carried until its driver writes the real one.
    """
    return BatchManifest(batch=batch, started_at=at, aa=aa).model_dump_json()


class BatchRunner:
    def __init__(  # noqa: PLR0913
        self,
        batches: BatchStore,
        schedules: ScheduleStore,
        client: AppClient,
        config: ConsoleConfig,
        starter: Starter,
        *,
        tick_seconds: float = _TICK_SECONDS,
        flush_seconds: float = _FLUSH_SECONDS,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._batches = batches
        self._schedules = schedules
        self._client = client
        self._config = config
        self._starter = starter
        self._tick_seconds = tick_seconds
        self._flush_seconds = flush_seconds
        self._clock = clock
        self._queue: asyncio.Queue[str] = asyncio.Queue()
        self._current: str | None = None
        self._process: BatchProcess | None = None
        self._cancel_requested = False

    def _settings(self) -> Settings:
        return self._schedules.settings(self._config.priced_models())

    def _record(
        self,
        row: BatchRecord,
        state: BatchState,
        *,
        reason: str | None = None,
        exit_code: int | None = None,
        stderr_tail: str | None = None,
    ) -> None:
        self._batches.set_state(
            row.batch,
            state,
            reason=reason,
            exit_code=exit_code,
            stderr_tail=stderr_tail,
        )
        if row.schedule_id is not None:
            self._schedules.set_last(row.schedule_id, row.batch, state)

    def _fresh_id(self, schedule: Schedule, now: datetime) -> str:
        base = batch_id(schedule, now)
        candidate, n = base, 1
        while self._batches.batch_row(candidate) is not None:
            n += 1
            candidate = f"{base}-{n}"
        return candidate

    async def _is_unchanged(self, schedule: Schedule) -> bool:
        try:
            version = await self._client.version()
        except (AppError, httpx.HTTPError):
            return False
        last = self._batches.last_finished_manifest(schedule.id)
        return unchanged(
            target_pins(version, self._config),
            None if last is None else BatchManifest.model_validate_json(last),
        )

    async def enqueue(
        self, schedule: Schedule, *, now: datetime, force: bool
    ) -> BatchRecord:
        batch = self._fresh_id(schedule, now)
        if not force and await self._is_unchanged(schedule):
            self._batches.record_skipped(
                batch, schedule.id, _UNCHANGED, now, _placeholder(batch, now)
            )
            self._schedules.set_last(schedule.id, batch, "skipped")
        else:
            self._batches.enqueue(
                batch,
                BatchRequest(
                    schedule_id=schedule.id,
                    kinds=schedule.kinds,
                    tier=schedule.tier,
                    only_names=schedule.only_names,
                    trials=trials_for(schedule, self._settings()),
                    until=schedule.until,
                    reuse=schedule.reuse,
                    aa=schedule.aa,
                    token_cap=schedule.token_cap,
                    eur_cap=schedule.eur_cap,
                    trigger="manual" if force else "schedule",
                ),
                now,
                _placeholder(batch, now, aa=schedule.aa),
            )
            self._schedules.set_last(schedule.id, batch, "queued")
            self._queue.put_nowait(batch)
        row = self._batches.batch_row(batch)
        if row is None:
            msg = "enqueued batch vanished"
            raise RuntimeError(msg)
        return row

    async def cancel(self, batch: str) -> bool:
        row = self._batches.batch_row(batch)
        if row is None:
            return False
        if row.state == "queued":
            self._record(row, "cancelled")
            return True
        if row.state == "running" and batch == self._current:
            self._cancel_requested = True
            if self._process is not None:
                self._process.terminate()
            return True
        return False

    async def tick(self, now: datetime) -> None:
        for schedule in self._schedules.list():
            last = self._batches.last_queued_at(schedule.id)
            if is_due(schedule, last, now):
                await self.enqueue(schedule, now=now, force=False)

    def recover(self) -> None:
        recovery = self._batches.recover()
        for batch, schedule_id in recovery.failed:
            if schedule_id is not None:
                self._schedules.set_last(schedule_id, batch, "failed")
        for batch in recovery.queued:
            self._queue.put_nowait(batch)

    async def tick_forever(self) -> None:
        while True:
            try:
                await self.tick(self._clock())
            except Exception:
                logger.exception("scheduler tick failed")
            await asyncio.sleep(self._tick_seconds)

    async def work_forever(self) -> None:
        while True:
            batch = await self._queue.get()
            try:
                await self._run(batch)
            except Exception:
                logger.exception("batch %s crashed the runner", batch)
            finally:
                self._current = None
                self._process = None

    async def _run(self, batch: str) -> None:
        row = self._batches.batch_row(batch)
        if row is None or row.state != "queued":
            return
        if row.schedule_id is not None and self._schedules.get(row.schedule_id) is None:
            # Deleting a schedule withdraws the runs it queued.
            self._record(row, "failed", reason="schedule deleted")
            return
        self._current = batch
        self._cancel_requested = False
        self._record(row, "running")
        result = await self._execute(row)
        if result is not None:
            await self._finish(row, *result)

    async def _execute(self, row: BatchRecord) -> tuple[int, str] | None:
        """Run one step to its end; None when it could not start (recorded)."""
        try:
            process = await self._starter.start(row.batch)
        except Exception as exc:
            logger.exception("batch %s could not start", row.batch)
            self._record(row, "failed", reason=f"could not start: {exc}")
            return None
        self._process = process
        if self._cancel_requested:
            process.terminate()
        code = await self._wait(row, process)
        return code, process.stderr_tail()

    async def _finish(self, row: BatchRecord, code: int, tail: str) -> None:
        current = self._batches.batch_row(row.batch)
        if self._cancel_requested:
            state: BatchState = "cancelled"
        elif current is not None and current.finished_at is not None:
            state = "finished"
        else:
            state = "failed"
        self._record(row, state, exit_code=code, stderr_tail=tail)

    async def _wait(self, row: BatchRecord, process: BatchProcess) -> int:
        waiting = asyncio.ensure_future(process.wait())
        try:
            while True:
                done, _ = await asyncio.wait({waiting}, timeout=self._flush_seconds)
                if done:
                    return waiting.result()
                self._batches.set_stderr_tail(row.batch, process.stderr_tail())
        finally:
            if not waiting.done():
                waiting.cancel()

    def shutdown(self) -> None:
        """Terminate the running process, if any."""
        if self._process is not None:
            self._process.terminate()
