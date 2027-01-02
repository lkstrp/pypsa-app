"""Console-tail generators, pages and job logs over a run's console.

Every reader takes the console (``_reads.Reader``) in chunks and cuts it into
bounded lines (``_lines.LineSplitter``), so none holds the whole log.

``console_sse`` and ``console_text`` share one polling loop (``_tail_chunks``) that
reads the console by byte offset. A run is done once its row reads terminal and one
further read still comes back empty, since the run job may still write after the compute
job finished and that read catches a line written before the row settled.
"""

from __future__ import annotations

import asyncio
from bisect import bisect_left
from collections import deque
from typing import TYPE_CHECKING

from pydantic import TypeAdapter

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Run
from pypsa_app.backend.schemas.run import ConsoleLine
from pypsa_app.backend.services.runs.console import _reads
from pypsa_app.backend.services.runs.console._lines import (
    LineSplitter,
    LineTagger,
    RawLine,
)
from pypsa_app.backend.services.runs.status import TERMINAL_STATUSES

if TYPE_CHECKING:
    import uuid
    from collections.abc import AsyncIterator, Iterator

# How long a poll waits before re-reading a run whose log has nothing new yet.
LOG_POLL_INTERVAL = 0.5

# One read at a time, generous enough that a chatty run rarely needs a second
# round trip per poll.
_CHUNK_SIZE = 65536
_CONSOLE_LINES = TypeAdapter(list[ConsoleLine])

# The most lines and bytes of text one JSON page holds.
PAGE_LINES = 5000
PAGE_BYTES = 4 * 1024 * 1024
# A job log is tagged from this much of the console's end and cut to its last bytes.
_JOB_LOG_WINDOW = 8 * 1024 * 1024
_JOB_LOG_BYTES = 64 * 1024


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


async def _tail_chunks(run_id: uuid.UUID) -> AsyncIterator[bytes]:
    """Yield the console log's bytes as they land, by offset.

    Keeps reading (and yielding) while a chunk comes back non-empty. On an
    empty read, checks the row: terminal drains every remaining chunk (to
    catch a backlog, however large, that landed in the gap between the
    empty read and the status check) before stopping for good; not yet
    terminal sleeps for ``LOG_POLL_INTERVAL`` and tries again.
    """
    reader = _reads.Reader(run_id)
    offset = 0
    while True:
        chunk = await asyncio.to_thread(reader.read, offset, _CHUNK_SIZE)
        if chunk:
            offset += len(chunk)
            yield chunk
            continue
        if await asyncio.to_thread(_row_terminal, run_id):
            while chunk := await asyncio.to_thread(reader.read, offset, _CHUNK_SIZE):
                offset += len(chunk)
                yield chunk
            return
        await asyncio.sleep(LOG_POLL_INTERVAL)


async def console_sse(run_id: uuid.UUID) -> AsyncIterator[bytes]:
    """Return the SSE-framed console stream.

    It has one frame per whole line, ``event: done`` once the run has settled and the
    log is drained.

    A partial trailing line is carried into the next chunk rather than framed early;
    whatever is left unterminated once the stream itself ends is flushed as one
    final frame. A line past 64 KiB is broken into several.
    """
    async for line in _tagged_lines(_tail_chunks(run_id)):
        yield sse_frame(line.model_dump_json())
    yield b"event: done\ndata: \n\n"


def _feed(tagger: LineTagger, raw: RawLine) -> list[ConsoleLine]:
    text = raw.data.decode("utf-8", errors="replace")
    return tagger.feed(text, continues=raw.continues)


async def _tagged_lines(chunks: AsyncIterator[bytes]) -> AsyncIterator[ConsoleLine]:
    """Split byte chunks into whole lines and tag them, flushing at the end."""
    splitter, tagger = LineSplitter(), LineTagger()
    async for chunk in chunks:
        for raw in splitter.push(chunk):
            for line in _feed(tagger, raw):
                yield line
    last = splitter.finish()
    if last is not None:
        for line in _feed(tagger, last):
            yield line
    for line in tagger.flush():
        yield line


def _index(
    reader: _reads.Reader, before: int | None
) -> tuple[list[tuple[int, int]], int, int]:
    """Count the console's lines up to ``before``, or to its end.

    Returns one ``(line_start, n)`` splitter state per chunk read, the number of
    lines counted and the number of bytes read.
    """
    splitter = LineSplitter()
    index: list[tuple[int, int]] = []
    offset = 0
    while before is None or splitter.n < before - 1:
        chunk = reader.read(offset, _CHUNK_SIZE)
        if not chunk:
            splitter.finish()
            break
        index.append((splitter.line_start, splitter.n))
        splitter.skip(chunk)
        offset += len(chunk)
    return index, splitter.n, offset


def _tagged_from(
    reader: _reads.Reader, line_start: int, n: int
) -> Iterator[ConsoleLine]:
    """Tag the console from the line at ``line_start``, which has ``n`` before it."""
    splitter, tagger = LineSplitter(line_start=line_start, n=n), LineTagger(n=n)
    offset = line_start
    while chunk := reader.read(offset, _CHUNK_SIZE):
        offset += len(chunk)
        for raw in splitter.push(chunk):
            yield from _feed(tagger, raw)
    last = splitter.finish()
    if last is not None:
        yield from _feed(tagger, last)
    yield from tagger.flush()


def page(
    run_id: uuid.UUID, *, before: int | None = None, limit: int = PAGE_LINES
) -> list[ConsoleLine]:
    """Return the last ``limit`` tagged lines numbered below ``before``, oldest first.

    ``before`` defaults to the end of the current console, never waiting for more.
    ``n`` counts from the console's start, so a page's first ``n`` is the ``before``
    of the page older than it. Past ``PAGE_BYTES`` of text the oldest lines are left
    out, keeping at least one. Tagging starts one or two chunks above the first
    line, so a block that opened earlier than that may be untagged at the top of a
    page.
    """
    reader = _reads.Reader(run_id)
    index, counted, _ = _index(reader, before)
    end = counted + 1 if before is None else min(before, counted + 1)
    if end <= 1:
        return []
    first = max(1, end - limit)
    holding = bisect_left(index, first, key=lambda entry: entry[1]) - 1
    kept: deque[tuple[ConsoleLine, int]] = deque()
    size = 0
    for line in _tagged_from(reader, *index[max(holding - 1, 0)]):
        if line.n >= end:
            break
        if line.n >= first:
            kept.append((line, len(line.text.encode())))
            size += kept[-1][1]
            while len(kept) > 1 and size > PAGE_BYTES:
                size -= kept.popleft()[1]
        if line.n == end - 1:
            break
    return [line for line, _ in kept]


def job_log(run_id: uuid.UUID, job: int, *, tail: int) -> str:
    """Return the job's last ``tail`` console lines, at most their last 64 KiB.

    The whole console is scanned to count its lines and only its last 8 MiB are
    tagged, so the result is empty when the job has no line there.
    """
    if tail <= 0:
        return ""
    reader = _reads.Reader(run_id)
    index, _, size = _index(reader, None)
    start = next((e for e in index if e[0] >= size - _JOB_LOG_WINDOW), None)
    if start is None:
        return ""
    kept: deque[str] = deque()
    chars = 0
    for line in _tagged_from(reader, *start):
        if line.job != job:
            continue
        kept.append(line.text)
        chars += len(line.text) + 1
        # A character is at least a byte, so what precedes 64 Ki of them is cut anyway.
        while len(kept) > tail or chars - len(kept[0]) - 1 >= _JOB_LOG_BYTES:
            chars -= len(kept.popleft()) + 1
    text = "\n".join(kept).encode()[-_JOB_LOG_BYTES:]
    return text.decode("utf-8", errors="ignore")


async def console_text(run_id: uuid.UUID) -> AsyncIterator[bytes]:
    """Plain-text console stream, raw bytes as they land, no framing.

    Ends when the run's row is terminal and the log has been drained, same
    settling rule as ``console_sse``.
    """
    async for chunk in _tail_chunks(run_id):
        yield chunk


def _page_json(run_id: uuid.UUID, before: int | None, limit: int) -> bytes:
    return _CONSOLE_LINES.dump_json(page(run_id, before=before, limit=limit))


async def console_json_bytes(
    run_id: uuid.UUID, *, before: int | None, limit: int
) -> bytes:
    """`page` serialised, so routes need no schema call."""
    return await asyncio.to_thread(_page_json, run_id, before, limit)


__all__ = [
    "LOG_POLL_INTERVAL",
    "PAGE_BYTES",
    "PAGE_LINES",
    "console_json_bytes",
    "console_sse",
    "console_text",
    "job_log",
    "page",
    "sse_frame",
]
