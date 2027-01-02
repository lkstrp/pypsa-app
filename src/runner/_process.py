"""Reading a child process with a limit on what is held of its output."""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
from typing import cast

__all__ = ["DEFAULT_MAX_OUTPUT", "OutputLimitExceeded", "communicate"]

# The most stdout of a command that is held, unless its caller says otherwise.
DEFAULT_MAX_OUTPUT = 16 * 1024 * 1024

# What one read takes from a pipe, and how much of the end of stderr is kept.
_CHUNK = 64 * 1024
# How long a killed child's pipes are read, as a process that left its group can
# hold them open.
_REAP_GRACE = 5.0


class OutputLimitExceeded(Exception):  # noqa: N818  # names the event
    """A child process printed more to stdout than its caller holds."""


async def communicate(
    proc: asyncio.subprocess.Process,
    *,
    stdin: bytes | None,
    timeout: float | None,  # noqa: ASYNC109 passed to asyncio.timeout
    max_output: int,
) -> tuple[bytes, bytes]:
    """Feed `proc` its input and read it to its end, returning stdout and stderr.

    Stdout past `max_output` bytes raises `OutputLimitExceeded`, and of stderr the
    last 64 KiB are kept. `proc` must have both output pipes and lead a session of
    its own: its process group is killed at the timeout (`TimeoutError`), at the
    limit and on a cancellation.
    """
    out, err = bytearray(), bytearray()
    tasks = [
        asyncio.create_task(_feed(proc.stdin, stdin)),
        asyncio.create_task(_collect(proc, out, max_output)),
        asyncio.create_task(_collect_end(proc, err)),
    ]
    try:
        async with asyncio.timeout(timeout):
            await asyncio.gather(*tasks)
            await proc.wait()
    except BaseException:
        # Shielded, so that a second cancellation still leaves no child behind.
        await asyncio.shield(_kill(proc, tasks))
        raise
    return bytes(out), bytes(err)


async def _feed(writer: asyncio.StreamWriter | None, data: bytes | None) -> None:
    if writer is None:
        return
    # A child may exit without reading its input.
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
        if data:
            writer.write(data)
            await writer.drain()
    writer.close()


async def _collect(
    proc: asyncio.subprocess.Process, out: bytearray, max_output: int
) -> None:
    stream = cast("asyncio.StreamReader", proc.stdout)
    while chunk := await stream.read(_CHUNK):
        out += chunk
        if len(out) > max_output:
            msg = f"printed more than {max_output} bytes"
            raise OutputLimitExceeded(msg)


async def _collect_end(proc: asyncio.subprocess.Process, err: bytearray) -> None:
    stream = cast("asyncio.StreamReader", proc.stderr)
    while chunk := await stream.read(_CHUNK):
        err += chunk
        del err[:-_CHUNK]


async def _discard(stream: asyncio.StreamReader | None) -> None:
    while stream is not None and await stream.read(_CHUNK):
        pass


async def _kill(
    proc: asyncio.subprocess.Process, tasks: list[asyncio.Task[None]]
) -> None:
    """Kill the process group of `proc` and reap `proc`."""
    for task in tasks:
        task.cancel()
    # macOS answers EPERM for a group of only dying processes.
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, signal.SIGKILL)
    await asyncio.gather(*tasks, return_exceptions=True)
    if proc.stdin is not None:
        proc.stdin.close()
    # A pipe left unread never ends, which can keep `wait` from returning.
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(_REAP_GRACE):
            await asyncio.gather(
                _discard(proc.stdout), _discard(proc.stderr), proc.wait()
            )
