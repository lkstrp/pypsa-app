"""The per-project locks, taken in the order workdir, tool call, history."""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import functools
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import text

from pypsa_app.backend.database import get_engine
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.workdir.paths import workdir_locks_dir
from runner.calls import see_out

if TYPE_CHECKING:
    import uuid
    from collections.abc import AsyncGenerator, Callable, Generator
    from concurrent.futures import Executor
    from contextlib import AbstractContextManager

# The first key of the two-int advisory locks.
_WORKDIR_NAMESPACE = 0x70797073  # "pyps"
_HISTORY_NAMESPACE = 0x70796869  # "pyhi"
_TOOL_CALL_NAMESPACE = 0x70797463  # "pytc"


# How long a request waits for the workdir lock, in seconds.
REQUEST_LOCK_WAIT = 10.0
# How long a writing tool call waits for the project's files, in seconds.
_TOOL_CALL_LOCK_WAIT = 60.0
_FIRST_PAUSE = 0.05
_LONGEST_PAUSE = 1.0
# A release must not queue behind whatever fills the loop's default threads.
_RELEASERS = ThreadPoolExecutor(max_workers=4, thread_name_prefix="lock-release")


class ToolCallRunningError(UnavailableError):
    """A tool call that writes the project's files is running."""


def workdir_lock(
    project_id: uuid.UUID, *, wait: float | None
) -> AbstractContextManager[None]:
    """Serialise the publishes, fills and rebuilds of one project across processes.

    A publish holds it through its uploads and a rebuild through its downloads, so
    what must not wait for the network takes `history_lock` alone. Raises
    `UnavailableError` when it is still held after `wait` seconds, None waits
    without a limit.
    """
    busy = functools.partial(
        UnavailableError,
        "The project's files are being prepared or published, try again shortly",
    )
    return _project_lock(
        project_id, _WORKDIR_NAMESPACE, f"{project_id}.lock", wait, busy
    )


def history_lock(project_id: uuid.UUID) -> AbstractContextManager[None]:
    """Serialise the commits of one project with what reads or rewrites its workdir.

    Taken inside `workdir_lock` and `tool_calls_held_off` by a caller that needs them.
    """
    busy = functools.partial(
        UnavailableError,
        "The project's history is being written, try again shortly",
    )
    return _project_lock(
        project_id, _HISTORY_NAMESPACE, f"{project_id}.history.lock", None, busy
    )


def tool_calls_held_off(
    project_id: uuid.UUID, *, wait: float | None
) -> AbstractContextManager[None]:
    """Keep `writing_tool_call` out of the project, once the running ones ended.

    Taken inside `workdir_lock` by a caller that needs both. Raises
    `ToolCallRunningError` when a call still runs after `wait` seconds, None waits
    without a limit.
    """
    busy = functools.partial(
        ToolCallRunningError,
        "The assistant is running a command in this project, try again once it is done",
    )
    return _project_lock(
        project_id, _TOOL_CALL_NAMESPACE, _tool_call_file(project_id), wait, busy
    )


@contextlib.asynccontextmanager
async def writing_tool_call(project_id: uuid.UUID) -> AsyncGenerator[None]:
    """Mark a tool call that writes the project's files, alongside any other one.

    Raises `UnavailableError` when `tool_calls_held_off` still keeps it out after
    a minute. A cancel never leaves the lock held.
    """
    deadline = time.monotonic() + _TOOL_CALL_LOCK_WAIT
    pause = _FIRST_PAUSE
    while True:
        release = functools.partial(_leave_tool_calls, project_id)
        entered, cancelled = await _run_to_end(
            functools.partial(_join_tool_calls, project_id)
        )
        if cancelled is not None:
            if entered.exception() is None and entered.result():
                await _run_to_end(release, _RELEASERS)
            raise cancelled
        if entered.result():
            break
        if time.monotonic() >= deadline:
            msg = "The project's files are being rewritten, try again shortly"
            raise UnavailableError(msg)
        await asyncio.sleep(pause)
        pause = min(pause * 2, _LONGEST_PAUSE)
    try:
        yield
    finally:
        await _release(release)


@dataclass
class _ToolCallHold:
    """This process's one hold on a project's shared tool-call lock."""

    attempt: AbstractContextManager[bool]
    calls: int = 1


# One lock connection per project, however many of its calls queue on the exec host.
_tool_call_holds: dict[uuid.UUID, _ToolCallHold] = {}
_tool_call_guard = threading.Lock()


def _join_tool_calls(project_id: uuid.UUID) -> bool:
    """Count one more call on the project's hold, taking it for the first."""
    with _tool_call_guard:
        hold = _tool_call_holds.get(project_id)
        if hold is not None:
            hold.calls += 1
            return True
        attempt = _try_project_lock(
            project_id,
            _TOOL_CALL_NAMESPACE,
            _tool_call_file(project_id),
            shared=True,
        )
        if attempt.__enter__():
            _tool_call_holds[project_id] = _ToolCallHold(attempt)
            return True
        attempt.__exit__(None, None, None)
        return False


def _leave_tool_calls(project_id: uuid.UUID) -> None:
    """Take one call off the project's hold, freeing it after the last."""
    with _tool_call_guard:
        hold = _tool_call_holds[project_id]
        hold.calls -= 1
        if hold.calls == 0:
            del _tool_call_holds[project_id]
            hold.attempt.__exit__(None, None, None)


async def _run_to_end[T](
    call: Callable[[], T], executor: Executor | None = None
) -> tuple[asyncio.Future[T], asyncio.CancelledError | None]:
    """Run `call` in a thread to its end, handing back a cancel that landed in it."""
    job = asyncio.get_running_loop().run_in_executor(executor, call)
    return job, await see_out(job)


async def _release(release: Callable[[], object]) -> None:
    """`_run_to_end` of a release, raising its error or the held back cancel."""
    job, cancelled = await _run_to_end(release, _RELEASERS)
    if cancelled is not None:
        raise cancelled
    job.result()


def _tool_call_file(project_id: uuid.UUID) -> str:
    return f"{project_id}.toolcall.lock"


@contextlib.contextmanager
def _project_lock(
    project_id: uuid.UUID,
    namespace: int,
    file_name: str,
    wait: float | None,
    busy: Callable[[], UnavailableError],
) -> Generator[None]:
    """Poll for the lock, so a waiter holds no database connection between tries."""
    deadline = None if wait is None else time.monotonic() + wait
    pause = _FIRST_PAUSE
    while True:
        with _try_project_lock(project_id, namespace, file_name) as held:
            if held:
                yield
                return
        if deadline is not None:
            left = deadline - time.monotonic()
            if left <= 0:
                raise busy()
            pause = min(pause, left)
        time.sleep(pause)
        pause = min(pause * 2, _LONGEST_PAUSE)


@contextlib.contextmanager
def _try_project_lock(
    project_id: uuid.UUID, namespace: int, file_name: str, *, shared: bool = False
) -> Generator[bool]:
    """Try the lock once, yielding whether this call holds it."""
    engine = get_engine()
    if engine.dialect.name != "postgresql":
        lock_dir = workdir_locks_dir()
        lock_dir.mkdir(parents=True, exist_ok=True)
        mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
        with (lock_dir / file_name).open("a") as handle:
            try:
                fcntl.flock(handle, mode | fcntl.LOCK_NB)
            except BlockingIOError:
                held = False
            else:
                held = True
            try:
                yield held
            finally:
                if held:
                    fcntl.flock(handle, fcntl.LOCK_UN)
        return
    key = int.from_bytes(project_id.bytes[:4], "big", signed=True)
    params = {"ns": namespace, "key": key}
    suffix = "_shared" if shared else ""
    take = text(f"SELECT pg_try_advisory_lock{suffix}(:ns, :key)")
    free = text(f"SELECT pg_advisory_unlock{suffix}(:ns, :key)")
    with engine.connect() as conn:
        held = bool(conn.execute(take, params).scalar_one())
        try:
            # The lock outlives the transaction, which must not stay open for the body.
            conn.commit()
            yield held
        finally:
            # A failed unlock must not hide the body's error.
            if held:
                with contextlib.suppress(Exception):
                    conn.rollback()
                    conn.execute(free, params)
                    conn.commit()
