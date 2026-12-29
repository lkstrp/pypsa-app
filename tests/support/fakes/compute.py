"""A scripted `ComputeBackend` double for the run body's lifecycle tests.

`FakeComputeBackend` walks a fixed sequence of backend responses, shared
because one run body (`worker/jobs/run/`) drives local and HPC runs alike.
"""

from __future__ import annotations

import asyncio
import posixpath
import sqlite3
import time
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.database import get_engine, new_session
from pypsa_app.backend.models import Run
from pypsa_app.backend.services.runs.compute import (
    ProposalState,
    PulledProposal,
    contained_path,
)
from pypsa_app.backend.services.runs.compute.adapter import (
    ComputeAdapter,
    in_process_surface,
)
from pypsa_app.backend.services.runs.compute.mirror import HubMirror
from pypsa_app.backend.services.runs.compute.resolve import resolver
from runner._backend import ShellBackend
from runner._config import RunnerConfig
from runner._errors import TransportError
from runner._models import (
    HealthResponse,
    JobStatusResponse,
    TailResponse,
    UsageSample,
)
from tests.support.fakes.transport import FakeTransport

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable

    from runner._control import Stream
    from runner._models import JobCreate

__all__ = [
    "FakeComputeBackend",
    "FakePullMirror",
    "LockProbeBackend",
    "delete_run",
    "install_fake_backend",
    "install_in_process_backend",
    "usage_answer",
]

# The default `health()` answer, matching the fixed value every caller got
# before `health_response` became settable.
_DEFAULT_HEALTH = HealthResponse(status="ok", transport=True, runtime="unsafe-process")


def usage_answer(seconds: float) -> list[UsageSample]:
    """One `usage()` answer, a single job's cumulative core-seconds."""
    return [
        UsageSample(
            job_id="j1", unit="core_second", quantity=seconds, watermark=seconds
        )
    ]


class FakePullMirror(HubMirror):
    """A cluster that holds one proposal the hub pulls, then marks delivered.

    `mark_fails` makes the marking fail the way an unreachable login node does.
    """

    def __init__(
        self,
        document: dict[str, Any],
        site_held: dict[str, int] | None = None,
        *,
        mark_fails: bool = False,
    ) -> None:
        self.document = document
        self.site_held = site_held or {}
        self.mark_fails = mark_fails
        self.delivered = False
        self.pulls = 0

    async def deliver_proposal(
        self, job_id: str, workdir: str
    ) -> ProposalState | PulledProposal:
        if self.delivered:
            return "delivered"
        self.pulls += 1
        return PulledProposal(document=self.document, site_held=self.site_held)

    async def mark_delivered(
        self, job_id: str, workdir: str, document: dict[str, Any]
    ) -> None:
        if self.mark_fails:
            msg = "login node unreachable"
            raise TransportError(msg)
        self.delivered = True


class FakeComputeBackend:
    """Walks a scripted sequence of backend job-status responses.

    ``create`` and ``status`` share one position in ``statuses``: the first
    call (``create``, or a bare ``status`` in a test that skips it) reads
    entry 0, and *every* call after that — another ``create`` retry included,
    since the launch task can retry a transient failure — advances one step
    further, holding on the last entry once exhausted. An entry that is an
    ``Exception`` instance is raised instead of returned. A returned entry's
    ``job_id`` is substituted for the one it was actually called with, the
    same way a real backend echoes it back.

    ``tail`` hands out ``console``/``events`` text one entry per call (each
    stream keeping its own position, holding on the last entry once
    exhausted; empty string once a stream's list is exhausted with none
    given), and reports ``exited`` off the current status rather than
    advancing anything itself. An entry that is an ``Exception`` instance is
    raised instead of returned, same as a ``statuses`` entry, so a test can
    script a transient tail failure on a specific call.

    ``health()`` returns ``health_response`` verbatim (default: a healthy
    ``unsafe-process`` report), mutable on the instance after construction —
    a startup-probe or `/health` test that only cares about health can build
    one with no ``statuses`` at all.

    ``usage()`` walks ``usage_samples``, one list per call, holding on the last
    entry once exhausted and answering ``[]`` when none is given. An ``Exception``
    entry is raised. ``usage_calls`` records ``(job_id, workdir, final)`` and
    ``events`` the order of ``usage`` and ``delete`` calls. ``on_usage`` runs with
    ``final`` when set, after the call is recorded and before it answers or raises,
    and ``usage()`` then yields once so a cancellation requested there lands.

    ``delete()`` raises ``delete_error`` while it is set and records nothing then.

    ``deliver_proposal()`` records the call, runs ``on_proposal`` when set (so a
    test can sleep or inspect the database mid-settle), then answers
    ``proposal_state`` or raises it.
    """

    def __init__(
        self,
        statuses: list[JobStatusResponse | Exception] = (),
        console: list[str | Exception] = (),
        events: list[str | Exception] = (),
        health_response: HealthResponse | None = _DEFAULT_HEALTH,
        *,
        shares_storage: bool = True,
        usage_samples: list[list[UsageSample] | Exception] = (),
        delete_error: Exception | None = None,
    ) -> None:
        self._shares_storage = shares_storage
        self.usage_samples = list(usage_samples)
        self.usage_calls: list[tuple[str, str, bool]] = []
        self.events: list[str] = []
        self._statuses = statuses
        self._console = list(console)
        self._events = list(events)
        self.health_response = health_response
        self.on_proposal: Callable[[], None] | None = None
        self.on_usage: Callable[[bool], None] | None = None
        self._position = 0
        self._console_calls = 0
        self._events_calls = 0
        self._current: JobStatusResponse | None = None
        self.created: list[tuple[str, JobCreate]] = []
        # When set, `create` reports it handed back an existing job.
        self.adopts = False
        # One `time.monotonic()` reading per `create` call, in order, so a
        # test can prove one run's launch happened only after another's.
        self.created_at: list[float] = []
        self.cancelled: list[str] = []
        self.deleted: list[str] = []
        self.delete_error = delete_error
        self.created_keep: list[list[str]] = []
        # What `deliver_proposal` answers or raises, and the calls it recorded.
        self.proposal_state: ProposalState | Exception = "none"
        # When set, `deliver_proposal` runs the real adapter over this mirror.
        self.pull_mirror: FakePullMirror | None = None
        self.proposals: list[tuple[str, str]] = []
        # Every (stream, offset) a tail call was made with, in order, so a
        # test can assert an offset actually carried forward across ticks.
        self.tail_calls: list[tuple[Stream, int]] = []
        self.health_calls = 0
        self.stop_calls = 0
        # Workdir-relative path -> file text, what `read_workdir_tail` serves.
        self.workdir_files: dict[str, str] = {}

    def _next(self, job_id: str) -> JobStatusResponse:
        index = min(self._position, len(self._statuses) - 1)
        self._position += 1
        entry = self._statuses[index]
        if isinstance(entry, Exception):
            raise entry
        current = entry.model_copy(update={"job_id": job_id})
        self._current = current
        return current

    @property
    def image_digest(self) -> None:
        return None

    async def start(self) -> None:
        pass

    async def stop(self) -> None:
        self.stop_calls += 1

    async def ensure_env(self, workdir: str) -> None:
        pass

    async def create(
        self, job_id: str, spec: JobCreate
    ) -> tuple[JobStatusResponse, bool]:
        self.created.append((job_id, spec))
        self.created_keep.append(spec.keep)
        self.created_at.append(time.monotonic())
        return self._next(job_id), not self.adopts

    async def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        return self._next(job_id)

    async def tail(
        self,
        job_id: str,
        workdir: str,
        stream: Stream,
        offset: int,
        limit: int = 65536,
    ) -> TailResponse:
        self.tail_calls.append((stream, offset))
        if stream == "console":
            index = min(self._console_calls, max(len(self._console) - 1, 0))
            entry = self._console[index] if self._console else ""
            self._console_calls += 1
        else:
            index = min(self._events_calls, max(len(self._events) - 1, 0))
            entry = self._events[index] if self._events else ""
            self._events_calls += 1
        if isinstance(entry, Exception):
            raise entry
        data = entry
        exited = self._current is not None and self._current.state == "exited"
        return TailResponse(
            stream=stream,
            offset=offset,
            next_offset=offset + len(data),
            data=data,
            exited=exited,
        )

    async def read_workdir_tail(
        self, workdir: str, path: str, limit: int
    ) -> str | None:
        text = self.workdir_files.get(path)
        return None if text is None else text[-limit:]

    async def workdir_relative(self, workdir: str, path: str) -> str | None:
        resolved = contained_path(workdir, path)
        if resolved is None:
            return None
        return posixpath.relpath(resolved, posixpath.normpath(workdir))

    async def cancel(self, job_id: str, workdir: str) -> JobStatusResponse:
        self.cancelled.append(job_id)
        return JobStatusResponse(job_id=job_id, state="exited", exit_code=None)

    async def delete(self, job_id: str, workdir: str) -> None:
        if self.delete_error is not None:
            raise self.delete_error
        self.events.append("delete")
        self.deleted.append(job_id)

    async def usage(
        self, job_id: str, workdir: str, *, final: bool = False
    ) -> list[UsageSample]:
        self.events.append("usage-final" if final else "usage")
        index = min(len(self.usage_calls), len(self.usage_samples) - 1)
        self.usage_calls.append((job_id, workdir, final))
        if self.on_usage is not None:
            self.on_usage(final)
            await asyncio.sleep(0)
        if index < 0:
            return []
        entry = self.usage_samples[index]
        if isinstance(entry, Exception):
            raise entry
        return entry

    async def health(self) -> HealthResponse:
        self.health_calls += 1
        return self.health_response

    @property
    def shares_storage(self) -> bool:
        return self._shares_storage

    async def deliver_proposal(self, job_id: str, workdir: str) -> ProposalState:
        self.proposals.append((job_id, workdir))
        if self.on_proposal is not None:
            self.on_proposal()
        if self.pull_mirror is not None:
            adapter = ComputeAdapter(
                ShellBackend(
                    FakeTransport(), RunnerConfig(local_runtime="unsafe-process")
                ),
                mirror=self.pull_mirror,
            )
            return await adapter.deliver_proposal(job_id, workdir)
        if isinstance(self.proposal_state, Exception):
            raise self.proposal_state
        return self.proposal_state


class LockProbeBackend(FakeComputeBackend):
    """Tries SQLite's write lock from a second connection on every ``usage()`` call.

    ``lock_probes`` records ``(final, error)``, the error None when the database was
    free to write.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.lock_probes: list[tuple[bool, str | None]] = []

    async def usage(
        self, job_id: str, workdir: str, *, final: bool = False
    ) -> list[UsageSample]:
        self.lock_probes.append((final, self._probe()))
        return await super().usage(job_id, workdir, final=final)

    @staticmethod
    def _probe() -> str | None:
        other = sqlite3.connect(get_engine().url.database, timeout=0.1)
        try:
            other.execute("BEGIN IMMEDIATE")
            other.rollback()
        except sqlite3.OperationalError as exc:
            return str(exc)
        finally:
            other.close()
        return None


def delete_run(run_id: uuid.UUID) -> None:
    """Delete the run in a session of its own, as another process would."""
    with new_session() as db:
        db.delete(db.get(Run, run_id))
        db.commit()


def install_fake_backend(fake: FakeComputeBackend) -> FakeComputeBackend:
    """Resolve every backend row to ``fake`` until the test ends.

    The fake bypasses a row's inactivity check, which lives in ``compute_backend_for``.
    """
    resolver.install(lambda _row: fake)
    return fake


def install_in_process_backend() -> None:
    """Resolve every backend row to the in-process executor until the test ends.

    For server-mode tests that execute a job, where the app itself refuses it.
    """
    resolver.install(lambda _row: ComputeAdapter(in_process_surface("unsafe-process")))
