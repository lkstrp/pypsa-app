"""Console-tail generators over a run's console (``_reads.Reader``).

``console_sse`` and ``console_text`` share one polling loop (``_tail_chunks``) that
reads the console by byte offset. A run is done once its row reads terminal and one
further read still comes back empty, since the run job may still write after the compute
job finished and that read catches a line written before the row settled.
"""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING

from pydantic import TypeAdapter

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Run
from pypsa_app.backend.schemas.run import ConsoleLine
from pypsa_app.backend.services.runs.console import _reads
from pypsa_app.backend.services.runs.status import TERMINAL_STATUSES

if TYPE_CHECKING:
    import uuid
    from collections.abc import AsyncIterator

    from pypsa_app.backend.services.access.stream_gate import StreamGate

# How long a poll waits before re-reading a run whose log has nothing new yet.
LOG_POLL_INTERVAL = 0.5

# One read at a time, generous enough that a chatty run rarely needs a second
# round trip per poll.
_CHUNK_SIZE = 65536
_CONSOLE_LINES = TypeAdapter(list[ConsoleLine])


_BLOCK_OPEN = re.compile(r"^(?:(?:local)?rule \S+|checkpoint \S+|Error in rule \S+):$")
_ERROR_OPEN = re.compile(r"^Error in rule \S+:$")
_JOB_LINE = re.compile(r"^Job (\d+):")
_FINISHED_LINE = re.compile(r"^Finished jobid: (\d+)")
_JOBID_LINE = re.compile(r"^\s+jobid: (\d+)")


class LineTagger:
    r"""Tag console lines with their Snakemake job id by the block grammar.

    A ``rule`` / ``checkpoint`` / ``Error in rule`` header opens a block of
    indented lines whose job is only named by the block's ``jobid:`` line, so
    the block is held until that line tags it whole, or until a non-indented
    line closes it and releases it untagged. ``Job N:`` and ``Finished jobid:
    N`` lines tag themselves. ``feed`` takes whole lines (one, or several
    joined by ``\n`` with no trailing newline) and returns the lines that
    became final, in order; ``flush`` releases a block still held at the end.
    ``n`` counts from 1 per tagger.
    """

    def __init__(self) -> None:
        self._n = 0
        self._held: list[ConsoleLine] = []
        self._in_block = False
        self._block_job: int | None = None
        self._error = False

    def feed(self, text: str) -> list[ConsoleLine]:
        out: list[ConsoleLine] = []
        for raw in text.split("\n"):
            self._n += 1
            line = ConsoleLine(n=self._n, text=raw, job=None, error=False)
            out.extend(self._feed_line(line))
        return out

    def flush(self) -> list[ConsoleLine]:
        released, self._held = self._held, []
        self._in_block = False
        self._block_job = None
        return released

    def _feed_line(self, line: ConsoleLine) -> list[ConsoleLine]:
        if self._in_block and re.match(r"\s", line.text):
            line.error = self._error
            if self._block_job is not None:
                line.job = self._block_job
                return [line]
            self._held.append(line)
            if m := _JOBID_LINE.match(line.text):
                self._block_job = int(m.group(1))
                for held in self._held:
                    held.job = self._block_job
                released, self._held = self._held, []
                return released
            return []
        released = self.flush()
        if _BLOCK_OPEN.match(line.text):
            self._in_block = True
            self._error = line.error = bool(_ERROR_OPEN.match(line.text))
            self._held = [line]
            return released
        if m := _JOB_LINE.match(line.text) or _FINISHED_LINE.match(line.text):
            line.job = int(m.group(1))
        return [*released, line]


class _AccessEndedError(Exception):
    """The gate refused, so the stream stops where it is."""


def sse_frame(message: str) -> bytes:
    """Frame one log message as a single SSE event.

    Shared by this module's two tail generators, the one place any run's
    console log gets SSE-framed. A message with embedded newlines (a
    traceback) needs one ``data:`` line per physical line, mirroring
    sse-starlette's own framing, since a bare line that happened to start
    with ``event:`` would otherwise read as SSE control syntax instead of
    log content, and everything past the first embedded blank line would
    silently vanish rather than continuing the same event.
    """
    body = "".join(f"data: {part}\n" for part in message.split("\n"))
    return (body + "\n").encode()


def _row_terminal(run_id: uuid.UUID) -> bool:
    """Return True once the run's row itself has settled terminal, or vanished."""
    with new_session() as db:
        run = db.get(Run, run_id)
        return run is None or run.status in TERMINAL_STATUSES


async def _tail_chunks(run_id: uuid.UUID, gate: StreamGate) -> AsyncIterator[bytes]:
    """Yield the console log's bytes as they land, by offset.

    Keeps reading (and yielding) while a chunk comes back non-empty. On an
    empty read, checks the row: terminal drains every remaining chunk (to
    catch a backlog, however large, that landed in the gap between the
    empty read and the status check) before stopping for good; not yet
    terminal sleeps for ``LOG_POLL_INTERVAL`` and tries again. Raises
    ``_AccessEndedError`` once ``gate`` refuses.
    """
    reader = _reads.Reader(run_id)
    offset = 0

    async def _read() -> bytes:
        chunk = await asyncio.to_thread(reader.read, offset, _CHUNK_SIZE)
        # Asked after the read, so nothing read past a refusal goes out.
        if not await gate.allows():
            raise _AccessEndedError
        return chunk

    while True:
        chunk = await _read()
        if chunk:
            offset += len(chunk)
            yield chunk
            continue
        if await asyncio.to_thread(_row_terminal, run_id):
            while chunk := await _read():
                offset += len(chunk)
                yield chunk
            return
        await asyncio.sleep(LOG_POLL_INTERVAL)


async def console_sse(run_id: uuid.UUID, gate: StreamGate) -> AsyncIterator[bytes]:
    """Return the SSE-framed console stream.

    It has one frame per whole line, ``event: done`` once the run has settled and the
    log is drained.

    A chunk boundary rarely lines up with a newline, so a partial trailing
    line is buffered and carried into the next chunk rather than framed
    early; whatever is left unterminated once the stream itself ends is
    flushed as one final frame.

    A refusal by ``gate`` sends no ``event: done``, as the client reads that as a
    finished run.
    """
    try:
        async for line in _tagged_lines(_tail_chunks(run_id, gate)):
            yield sse_frame(line.model_dump_json())
    except _AccessEndedError:
        return
    yield b"event: done\ndata: \n\n"


async def _tagged_lines(chunks: AsyncIterator[bytes]) -> AsyncIterator[ConsoleLine]:
    """Split byte chunks into whole lines and tag them, flushing at the end."""
    tagger = LineTagger()
    buffer = b""
    async for chunk in chunks:
        buffer += chunk
        *lines, buffer = buffer.split(b"\n")
        for line in lines:
            for tagged in tagger.feed(line.decode("utf-8", errors="replace")):
                yield tagged
    if buffer:
        for tagged in tagger.feed(buffer.decode("utf-8", errors="replace")):
            yield tagged
    for tagged in tagger.flush():
        yield tagged


async def console_json(run_id: uuid.UUID) -> list[ConsoleLine]:
    """Return the whole current console, tagged.

    It is a snapshot, never waiting for terminal.
    """
    return await asyncio.to_thread(lines, run_id)


def lines(
    run_id: uuid.UUID, *, job: int | None = None, tail: int | None = None
) -> list[ConsoleLine]:
    """Return the run's console tagged.

    It is narrowed to ``job``, then cut to the last ``tail``.
    """
    tagger = LineTagger()
    out: list[ConsoleLine] = []
    buffer = b""
    reader = _reads.Reader(run_id)
    offset = 0
    while chunk := reader.read(offset, _CHUNK_SIZE):
        offset += len(chunk)
        buffer += chunk
        *whole, buffer = buffer.split(b"\n")
        for raw in whole:
            out += tagger.feed(raw.decode("utf-8", errors="replace"))
    if buffer:
        out += tagger.feed(buffer.decode("utf-8", errors="replace"))
    out += tagger.flush()
    if job is not None:
        out = [line for line in out if line.job == job]
    if tail is not None:
        out = out[-tail:] if tail > 0 else []
    return out


async def console_text(run_id: uuid.UUID, gate: StreamGate) -> AsyncIterator[bytes]:
    """Plain-text console stream, raw bytes as they land, no framing.

    Ends once the run's row is terminal and the log is drained. A refusal by ``gate``
    raises, which aborts the response: plain text has no end marker, so a clean end
    would pass a cut log off as a whole one.
    """
    async for chunk in _tail_chunks(run_id, gate):
        yield chunk


async def console_json_bytes(run_id: uuid.UUID) -> bytes:
    """`console_json` serialised, so routes need no schema call."""
    return _CONSOLE_LINES.dump_json(await console_json(run_id))


__all__ = [
    "LOG_POLL_INTERVAL",
    "LineTagger",
    "console_json",
    "console_json_bytes",
    "console_sse",
    "console_text",
    "lines",
    "sse_frame",
]
