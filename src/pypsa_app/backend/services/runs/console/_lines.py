"""Cut console bytes into lines of bounded length and tag them by Snakemake job."""

from __future__ import annotations

import re
from typing import NamedTuple

from pypsa_app.backend.schemas.run import ConsoleLine

# A longer line is broken, so no reader ever holds more than this of one line.
LINE_LIMIT = 64 * 1024
# A block still waiting for its job id is given up at either size.
_HELD_LINES = 1000
_HELD_CHARS = 1024 * 1024


class RawLine(NamedTuple):
    """A line's bytes, ``continues`` when a break put it after the line's start."""

    data: bytes
    continues: bool


class LineSplitter:
    """Split console bytes, fed in chunks, into lines of at most ``LINE_LIMIT`` bytes.

    A line is broken at exactly ``LINE_LIMIT`` bytes from its start once a further
    byte that is not a newline arrives, so breaks depend on the line start alone,
    never on chunk borders. A character cut by a break decodes to replacement
    characters. ``line_start`` is the console offset of the line not yet complete
    and ``n`` the number of lines before it. One instance is fed either by ``push``
    or by ``skip``, never both.
    """

    def __init__(self, *, line_start: int = 0, n: int = 0) -> None:
        self._line_start = line_start
        self._n = n
        self._size = 0
        self._continues = False
        self._buffer = bytearray()

    @property
    def line_start(self) -> int:
        return self._line_start

    @property
    def n(self) -> int:
        return self._n

    def push(self, chunk: bytes) -> list[RawLine]:
        """Return the lines that ``chunk`` completes, without their newlines."""
        lines: list[RawLine] = []
        self._walk(chunk, lines)
        return lines

    def skip(self, chunk: bytes) -> None:
        """Advance ``n`` and ``line_start`` like ``push`` without building lines."""
        head = chunk.find(b"\n") + 1
        if not head or len(chunk) - head > LINE_LIMIT:
            self._walk(chunk, None)
            return
        self._walk(chunk[:head], None)
        # No line of a rest this short is forced to break, so one pass counts them.
        end = chunk.rfind(b"\n") + 1
        self._n += chunk.count(b"\n", head)
        self._line_start += end - head
        self._size = len(chunk) - end

    def finish(self) -> RawLine | None:
        """Return the unterminated last line, None when there is none."""
        if not self._size:
            return None
        line = RawLine(bytes(self._buffer), self._continues)
        self._end_line(self._size)
        return line

    def _walk(self, chunk: bytes, lines: list[RawLine] | None) -> None:
        pos = 0
        while pos < len(chunk):
            room = LINE_LIMIT - self._size
            newline = chunk.find(b"\n", pos, pos + room + 1)
            forced = newline < 0 and len(chunk) - pos > room
            end = newline if newline >= 0 else min(pos + room, len(chunk))
            if lines is not None:
                self._buffer += chunk[pos:end]
            self._size += end - pos
            pos = end
            if newline < 0 and not forced:
                return
            if lines is not None:
                lines.append(RawLine(bytes(self._buffer), self._continues))
            self._continues = forced
            if newline >= 0:
                pos += 1
                self._end_line(self._size + 1)
            else:
                self._end_line(self._size)

    def _end_line(self, length: int) -> None:
        self._line_start += length
        self._n += 1
        self._size = 0
        self._buffer.clear()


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
    line closes it and releases it untagged. A block still held at 1,000 lines or
    1 MiB of text is released untagged and closed, so its later indented lines
    stay untagged. ``Job N:`` and ``Finished jobid:
    N`` lines tag themselves. ``feed`` takes whole lines (one, or several
    joined by ``\n`` with no trailing newline) and returns the lines that
    became final, in order. With ``continues`` the text is the next piece of a
    broken line: it stays in that line's block, or outside a block takes that
    line's job, and is never matched as a line start. ``flush`` releases a block
    still held at the end. ``n`` counts on from the given number of lines before
    the first one fed.
    """

    def __init__(self, *, n: int = 0) -> None:
        self._n = n
        self._held: list[ConsoleLine] = []
        self._held_chars = 0
        self._in_block = False
        self._block_job: int | None = None
        self._error = False
        self._line_job: int | None = None  # of the last line outside a block

    def feed(self, text: str, *, continues: bool = False) -> list[ConsoleLine]:
        out: list[ConsoleLine] = []
        for raw in text.split("\n"):
            self._n += 1
            line = ConsoleLine(n=self._n, text=raw, job=None, error=False)
            out.extend(self._feed_line(line, continues=continues))
        return out

    def flush(self) -> list[ConsoleLine]:
        released, self._held = self._held, []
        self._in_block = False
        self._block_job = None
        return released

    def _feed_line(self, line: ConsoleLine, *, continues: bool) -> list[ConsoleLine]:
        if self._in_block and (continues or re.match(r"\s", line.text)):
            line.error = self._error
            if self._block_job is not None:
                line.job = self._block_job
                return [line]
            self._held.append(line)
            self._held_chars += len(line.text)
            if not continues and (m := _JOBID_LINE.match(line.text)):
                self._block_job = int(m.group(1))
                for held in self._held:
                    held.job = self._block_job
                released, self._held = self._held, []
                return released
            if len(self._held) >= _HELD_LINES or self._held_chars >= _HELD_CHARS:
                return self.flush()
            return []
        released = self.flush()
        if not continues:
            m = _JOB_LINE.match(line.text) or _FINISHED_LINE.match(line.text)
            self._line_job = int(m.group(1)) if m else None
            if _BLOCK_OPEN.match(line.text):
                self._in_block = True
                self._error = line.error = bool(_ERROR_OPEN.match(line.text))
                self._held = [line]
                self._held_chars = len(line.text)
                return released
        line.job = self._line_job
        return [*released, line]
