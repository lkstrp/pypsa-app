"""The monitor cuts live console segments on a cadence, finalize flushes the rest."""

from __future__ import annotations

import asyncio
import json
import threading
import uuid
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.bucket import client as bucket_client
from pypsa_app.backend.database import new_session
from pypsa_app.backend.jobs import queue
from pypsa_app.backend.models import Project, Run, RunLogState, RunStatus
from pypsa_app.backend.services.assistant.run_view import build_run_view
from pypsa_app.backend.services.runs import console
from pypsa_app.worker.jobs.archive_log import entry as archive_entry
from pypsa_app.worker.jobs.run._monitor import CUT_TASK_PREFIX
from runner._models import JobStatusResponse
from tests.support.bucket import FailingBucket, WrappedBucket
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend
from tests.support.fakes.console_tail import FakeTail, LargeTail
from tests.support.hubstore import hub_bucket
from tests.support.log_segments import segment_rows
from tests.support.memory import peak_traced
from tests.support.settings import settings_override
from tests.support.timing import FakeClock, fast_timing
from tests.support.waiting import async_wait_for, wait_for
from tests.worker.jobs.run.helpers import (
    _adopt,
    _backend,
    _execute,
    _make_checkout_dir,
    _queued_run,
    _running_run,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session

    from pypsa_app.backend.bucket import Bucket

RUNNING = JobStatusResponse(job_id="x", state="running")
EXITED = JobStatusResponse(job_id="x", state="exited", exit_code=0)
INTERVAL = 10.0


@pytest.fixture
def world(
    store_env, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Session, Project, Bucket]]:
    db, _user, project = store_env
    settings_override(mode="server")
    yield from ((db, project, b) for b in hub_bucket(monkeypatch))


def _timing():
    return fast_timing(FakeClock(), monitor_interval=INTERVAL)


class _AfterFirstCut(FakeComputeBackend):
    """Serves the console's ``held`` drain only once the run has a segment row.

    The cut runs off the loop, so this pins which bytes the monitor's cut holds.
    """

    def __init__(self, *a: object, held: int, **k: object) -> None:
        super().__init__(*a, **k)
        self._held = held
        self.db: Session | None = None
        self.run_id: uuid.UUID | None = None

    async def tail(self, job_id: str, workdir: str, stream, offset: int, limit=65536):
        if stream == "console" and self._console_calls == self._held:
            assert self.db is not None
            await async_wait_for(
                lambda: segment_rows(self.db, self.run_id) or None, timeout=5
            )
        return await super().tail(job_id, workdir, stream, offset, limit)


async def test_the_monitor_cuts_a_segment_by_time(world) -> None:
    db, project, _bkt = world
    backend = _AfterFirstCut(
        [RUNNING] * 7 + [EXITED],
        console=["hello\n", "", "", "", "", "", "later\n"],
        shares_storage=False,
        held=6,
    )
    install_fake_backend(backend)
    run = _queued_run(db, project, _backend(db))
    backend.db, backend.run_id = db, run.id

    await _execute(run, _timing())

    # The monitor cut "hello" once 30 s passed on the fake clock, finalize the rest.
    assert [(r.offset, r.length) for r in segment_rows(db, run.id)] == [(0, 6), (6, 6)]


async def test_the_monitor_cuts_a_segment_by_size(world) -> None:
    db, project, _bkt = world
    settings_override(
        mode="server", runs={"log_segment_seconds": 3600, "log_segment_bytes": 4096}
    )
    chunk = "x" * 4095 + "\n"
    backend = _AfterFirstCut(
        [RUNNING, RUNNING, EXITED], console=[chunk, chunk], shares_storage=False, held=1
    )
    install_fake_backend(backend)
    run = _queued_run(db, project, _backend(db))
    backend.db, backend.run_id = db, run.id

    await _execute(run, _timing())

    # The first tick's 4096 bytes reach the threshold and cut, a later cut the rest.
    rows = segment_rows(db, run.id)
    assert [(r.offset, r.length) for r in rows[:2]] == [
        (0, len(chunk)),
        (len(chunk), len(chunk)),
    ]
    assert sum(r.length for r in rows) == len(console.tail(run.id, 1 << 20).encode())


async def test_a_raising_cut_leaves_the_run_completing(world) -> None:
    db, project, bkt = world
    down = FailingBucket(bkt, "presign_put")
    bucket_client.install(down)
    install_fake_backend(
        FakeComputeBackend(
            [RUNNING] * 5 + [EXITED],
            console=["hello\n", ""],
            shares_storage=False,
        )
    )
    run = _queued_run(db, project, _backend(db))

    await _execute(run, _timing())

    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.COMPLETED
    assert down.refused == 2  # the monitor did not retry in place, finalize still ran
    assert segment_rows(db, run.id) == []


class _AfterFailedCut(FakeComputeBackend):
    """Holds the second console drain until the first tick's cut has failed.

    The cut runs off the loop, so without this every later tick would still find it
    running and skip the size trigger whatever the back-off does.
    """

    def __init__(self, *a: object, down: FailingBucket, **k: object) -> None:
        super().__init__(*a, **k)
        self._down = down

    async def tail(self, job_id: str, workdir: str, stream, offset: int, limit=65536):
        if stream == "console" and self._console_calls == 1:
            await async_wait_for(
                lambda: (self._down.refused == 1 and not _cut_running()) or None,
                timeout=5,
            )
        return await super().tail(job_id, workdir, stream, offset, limit)


def _cut_running() -> bool:
    return any(
        t.get_name().startswith(CUT_TASK_PREFIX) and not t.done()
        for t in asyncio.all_tasks()
    )


async def test_a_failed_cut_waits_for_new_output_before_the_size_trigger(
    world,
) -> None:
    db, project, bkt = world
    settings_override(
        mode="server", runs={"log_segment_seconds": 3600, "log_segment_bytes": 4096}
    )
    down = FailingBucket(bkt, "presign_put")
    bucket_client.install(down)
    install_fake_backend(
        _AfterFailedCut(
            [RUNNING] * 5 + [EXITED],
            console=["x" * 4095 + "\n", ""],
            shares_storage=False,
            down=down,
        )
    )
    run = _queued_run(db, project, _backend(db))

    await _execute(run, _timing())

    # Ticks 2 to 5 see the failed cut collected and no new output, so none cuts.
    assert down.refused == 2  # one cut on the first tick, one from finalize


class _RecordingBucket(WrappedBucket):
    """The world's bucket recording the run's `git_sha` at each segment upload."""

    def __init__(self, real: Bucket) -> None:
        super().__init__(real)
        self.run_id: uuid.UUID | None = None
        self.seen: list[str | None] = []

    def presign_put(self, digest: str, *a: object, **k: object) -> str:
        with new_session() as s:
            self.seen.append(s.get_one(Run, self.run_id).git_sha)
        return self._real.presign_put(digest, *a, **k)


async def test_the_cut_runs_after_the_tick_commits_the_status(world) -> None:
    db, project, bkt = world
    settings_override(mode="server", runs={"log_segment_seconds": 5})
    recording = _RecordingBucket(bkt)
    bucket_client.install(recording)
    statuses = [
        JobStatusResponse(job_id="x", state="running", git_sha=f"sha{i}")
        for i in range(3)
    ]
    install_fake_backend(
        FakeComputeBackend(
            [*statuses, EXITED], console=["a\n", "b\n"], shares_storage=False
        )
    )
    run = _queued_run(db, project, _backend(db))
    recording.run_id = run.id

    await _execute(run, _timing())

    # Launch polls sha0, the first tick sha1 is too early to cut, the second cuts.
    assert recording.seen[0] == "sha2"


class _StallingBucket(WrappedBucket):
    """The world's bucket whose uploads hang until the monitor polled ``polls`` times.

    ``released`` is False when the wait timed out, the loop stuck behind the cut.
    """

    def __init__(self, real: Bucket, backend: FakeComputeBackend, polls: int) -> None:
        super().__init__(real)
        self._backend = backend
        self._polls = polls
        self.released: bool | None = None

    def presign_put(self, digest: str, *a: object, **k: object) -> str:
        if self.released is None:
            try:
                wait_for(
                    lambda: self._backend._position >= self._polls or None,
                    timeout=5,
                    interval=0.01,
                )
            except AssertionError:
                self.released = False
            else:
                self.released = True
        return self._real.presign_put(digest, *a, **k)


async def test_a_hanging_cut_does_not_hold_up_the_status_polls(world) -> None:
    db, project, bkt = world
    settings_override(mode="server", runs={"log_segment_seconds": 5})
    statuses = [RUNNING] * 6 + [EXITED]
    backend = FakeComputeBackend(
        statuses, console=["hello\n", ""], shares_storage=False
    )
    install_fake_backend(backend)
    stalling = _StallingBucket(bkt, backend, polls=len(statuses))
    bucket_client.install(stalling)
    run = _queued_run(db, project, _backend(db))

    await _execute(run, _timing())

    assert stalling.released is True
    db.expire_all()
    assert db.get(Run, run.id).status is RunStatus.COMPLETED
    assert [(r.offset, r.length) for r in segment_rows(db, run.id)] == [(0, 6)]


async def test_an_adopting_worker_without_the_local_log_keeps_cutting(world) -> None:
    db, project, _bkt = world
    _make_checkout_dir(project)
    run = _running_run(db, project, _backend(db))
    console.append(run.id, "first\n")
    console.flush_segment(run.id)
    console.local_path(run.id).unlink()
    install_fake_backend(
        FakeComputeBackend(
            [RUNNING, EXITED], console=["first\nsecond\n", ""], shares_storage=False
        )
    )

    await _adopt(run)

    # The new worker drains from 0, so its file lines up with the segments.
    assert [(r.offset, r.length) for r in segment_rows(db, run.id)] == [(0, 6), (6, 7)]


class _UnlinksTheLog(FakeComputeBackend):
    """Deletes the run's local log before serving the second console drain."""

    def __init__(self, *a: object, **k: object) -> None:
        super().__init__(*a, **k)
        self.run_id: uuid.UUID | None = None

    async def tail(self, job_id: str, workdir: str, stream, offset: int, limit=65536):
        if stream == "console" and self._console_calls == 1:
            assert self.run_id is not None
            console.local_path(self.run_id).unlink()
        return await super().tail(job_id, workdir, stream, offset, limit)


async def test_a_log_lost_mid_run_regrows_at_its_offset_and_is_not_cut(world) -> None:
    db, project, _bkt = world
    _make_checkout_dir(project)
    run = _running_run(db, project, _backend(db))
    console.append(run.id, "first\n")
    console.flush_segment(run.id)
    backend = _UnlinksTheLog(
        [RUNNING, RUNNING, EXITED], console=["", "second\n", ""], shares_storage=False
    )
    backend.run_id = run.id
    install_fake_backend(backend)

    await _adopt(run)

    # The fresh file starts at backend offset 6, so cutting it would shift bytes.
    assert [(r.offset, r.length) for r in segment_rows(db, run.id)] == [(0, 6)]


class _HungBucket(WrappedBucket):
    """The world's bucket whose uploads hang until ``release`` is set."""

    def __init__(self, real: Bucket) -> None:
        super().__init__(real)
        self.release = threading.Event()
        self.calls = 0

    def presign_put(self, digest: str, *a: object, **k: object) -> str:
        self.calls += 1
        self.release.wait(timeout=10)
        return self._real.presign_put(digest, *a, **k)


async def test_a_hung_bucket_does_not_hold_up_the_terminal(world) -> None:
    db, project, bkt = world
    settings_override(mode="server", runs={"log_segment_seconds": 5})
    install_fake_backend(
        FakeComputeBackend(
            [RUNNING] * 6 + [EXITED], console=["hello\n", ""], shares_storage=False
        )
    )
    hung = _HungBucket(bkt)
    bucket_client.install(hung)
    run = _queued_run(db, project, _backend(db))

    try:
        await asyncio.wait_for(
            _execute(
                run,
                fast_timing(
                    FakeClock(), monitor_interval=INTERVAL, segment_cut_timeout=0.2
                ),
            ),
            timeout=5,
        )
        db.expire_all()
        assert db.get(Run, run.id).status is RunStatus.COMPLETED
        assert hung.calls >= 1
    finally:
        hung.release.set()
        await async_wait_for(lambda: not _cut_running() or None, timeout=5)


class _ByOffset(FakeComputeBackend):
    """Serves the console from `log` by offset, exited as the last status says."""

    def __init__(self, *a: object, log: FakeTail | LargeTail, **k: object) -> None:
        super().__init__(*a, **k)
        self.log = log

    async def tail(self, job_id: str, workdir: str, stream, offset: int, limit=65536):
        if stream != "console":
            return await super().tail(job_id, workdir, stream, offset, limit)
        chunk = await self.log(offset, limit)
        exited = self._current is not None and self._current.state == "exited"
        return chunk.model_copy(update={"exited": exited})


async def _run_capped(db, project, log: FakeTail | LargeTail) -> Run:
    """Execute and archive a run that prints `log` under a 1 MiB console limit."""
    settings_override(mode="server", runs={"log_max_bytes": 1 << 20})
    backend = _ByOffset([RUNNING] * 4 + [EXITED], log=log, shares_storage=False)
    install_fake_backend(backend)
    run = _queued_run(db, project, _backend(db))

    await _execute(run, _timing())
    assert await asyncio.to_thread(archive_entry, run.id) == queue.Outcome.SETTLED

    db.expire_all()
    return db.get(Run, run.id)


async def test_a_capped_run_reads_the_same_through_every_reader(world) -> None:
    db, project, _bkt = world
    printed = "rule a:\n    jobid: 1\n    " + "y" * 5_000_000 + "\n" + "short\n" * 2000

    run = await _run_capped(db, project, FakeTail(printed))

    assert (run.status, run.log_state) == (RunStatus.COMPLETED, RunLogState.PARTIAL)
    frames = [frame async for frame in console.console_sse(run.id)]
    assert frames[-1] == b"event: done\ndata: \n\n"
    streamed = [json.loads(f.removeprefix(b"data: ")) for f in frames[:-1]]
    assert streamed[-1]["text"] == (
        "[pypsa-app] Console output stops here: the run reached the limit of"
        " 1048576 bytes. Later output is not kept."
    )
    page = json.loads(
        await console.console_json_bytes(run.id, before=None, limit=console.PAGE_LINES)
    )
    assert 0 < len(page) <= 5000
    assert page == streamed[-len(page) :]
    view = build_run_view(run, session_id=uuid.uuid4(), log_lines=0, job=1)
    # The job's lines pass 64 KiB, so its log is cut to the last of them.
    assert len(view.job_log.encode()) == 64 * 1024


@pytest.mark.slow
async def test_the_monitor_stops_reading_a_2_gb_console_once_capped(world) -> None:
    db, project, _bkt = world
    log = LargeTail(2 << 30)

    with peak_traced() as peak:
        run = await _run_capped(db, project, log)

    assert run.log_state is RunLogState.PARTIAL
    notice = (
        "\n[pypsa-app] Console output stops here: the run reached the limit of"
        " 1048576 bytes. Later output is not kept.\n"
    )
    assert console.tail(run.id, 2 << 20) == "x" * (1 << 20) + notice
    # The first tick's batch fills the log, the second caps it, none follows.
    assert len(log.calls) == 32
    assert peak.bytes < 32 * 1024 * 1024
