"""Unit tests for ``services/runs/console``'s two console-tail generators.

Driven directly against a run row in the test database (the spec's seam for
this module) and the on-disk console log ``services/runs/console`` reads,
no HTTP layer involved — the route wrapper is Task 5's concern.
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Run, RunLogState, RunStatus
from pypsa_app.backend.schemas.run import ConsoleLine
from pypsa_app.backend.services.runs import console
from pypsa_app.backend.services.runs.console import _stream
from tests.support.log_polls import LogPolls

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable

    from sqlalchemy.orm import Session


def _flip_terminal(run_id: uuid.UUID, status: RunStatus) -> None:
    with new_session() as db:
        row = db.get(Run, run_id)
        row.status = status
        db.commit()


def test_sse_frame_formats_one_data_line_per_message() -> None:
    assert console.sse_frame("hello") == b"data: hello\n\n"


async def test_console_sse_flushes_a_trailing_partial_line_at_the_end(
    db: Session, make_run: Callable[..., Run]
) -> None:
    run = make_run(status=RunStatus.COMPLETED)
    console.append(run.id, "line one\nno newline here")

    frames = [frame async for frame in console.console_sse(run.id)]

    assert frames == [
        console.sse_frame(
            ConsoleLine(n=1, text="line one", job=None, error=False).model_dump_json()
        ),
        console.sse_frame(
            ConsoleLine(
                n=2, text="no newline here", job=None, error=False
            ).model_dump_json()
        ),
        b"event: done\ndata: \n\n",
    ]


async def test_console_sse_delivers_a_line_written_after_the_first_empty_read(
    db: Session, monkeypatch: pytest.MonkeyPatch, make_run: Callable[..., Run]
) -> None:
    """A line that lands only after a RUNNING row has already polled empty
    once is still delivered, once the row turns terminal."""
    run = make_run(status=RunStatus.RUNNING)
    monkeypatch.setattr(_stream, "LOG_POLL_INTERVAL", 0.01)
    polls = LogPolls(monkeypatch)

    async def _mutate() -> None:
        await polls.until(1)
        console.append(run.id, "late line\n")
        await asyncio.to_thread(_flip_terminal, run.id, RunStatus.COMPLETED)

    task = asyncio.create_task(_mutate())
    frames = [frame async for frame in console.console_sse(run.id)]
    await task

    assert frames == [
        console.sse_frame(
            ConsoleLine(n=1, text="late line", job=None, error=False).model_dump_json()
        ),
        b"event: done\ndata: \n\n",
    ]


async def test_console_text_drains_a_multi_chunk_backlog_found_at_the_terminal_check(
    db: Session, monkeypatch: pytest.MonkeyPatch, make_run: Callable[..., Run]
) -> None:
    """The production race this guards: the flow's last append and its
    terminal commit can land in the gap between an empty read and the
    terminal check that follows it. However large that trailing backlog
    turns out to be once discovered, every byte of it must still reach the
    caller before the stream ends — not just one chunk's worth."""
    run = make_run(status=RunStatus.RUNNING)
    monkeypatch.setattr(_stream, "_CHUNK_SIZE", 8)
    backlog = b"0123456789ABCDEFGHIJ"  # 20 bytes: more than two 8-byte chunks
    appended = False

    def _late_backlog(run_id: uuid.UUID) -> None:
        # Simulates the flow appending its final output and committing the
        # terminal status in the narrow window between the tail loop's empty
        # read and this very status check.
        nonlocal appended
        if not appended:
            appended = True
            console.append(run_id, backlog.decode())
            _flip_terminal(run_id, RunStatus.COMPLETED)

    LogPolls(monkeypatch, before=_late_backlog)

    chunks = [chunk async for chunk in console.console_text(run.id)]

    assert b"".join(chunks) == backlog


async def test_console_text_streams_bytes_incrementally_and_stops_on_terminal(
    db: Session, monkeypatch: pytest.MonkeyPatch, make_run: Callable[..., Run]
) -> None:
    run = make_run(status=RunStatus.RUNNING)
    monkeypatch.setattr(_stream, "LOG_POLL_INTERVAL", 0.01)
    polls = LogPolls(monkeypatch)
    console.append(run.id, "first\n")

    async def _mutate() -> None:
        await polls.until(1)
        console.append(run.id, "second\n")
        await polls.until(2)
        await asyncio.to_thread(_flip_terminal, run.id, RunStatus.COMPLETED)

    task = asyncio.create_task(_mutate())
    chunks = [chunk async for chunk in console.console_text(run.id)]
    await task

    assert b"".join(chunks) == b"first\nsecond\n"
    assert len(chunks) >= 2


# --- line splitting ------------------------------------------------------

LIMIT = 64 * 1024


def _split(data: bytes, step: int) -> list[bytes]:
    splitter = console.LineSplitter()
    out = []
    for i in range(0, len(data), step):
        out += splitter.push(data[i : i + step])
    last = splitter.finish()
    return [line.data for line in (out if last is None else [*out, last])]


@pytest.mark.parametrize("step", [1, 7, LIMIT, 10 * LIMIT])
def test_a_line_breaks_at_64_kib_whatever_the_chunk_borders(step: int) -> None:
    data = b"a" * LIMIT + b"\n" + b"b" * (LIMIT + 1) + b"\n\nc"

    assert _split(data, step) == [b"a" * LIMIT, b"b" * LIMIT, b"b", b"", b"c"]


def test_a_full_line_at_the_end_of_the_console_stays_one_line() -> None:
    assert _split(b"a" * LIMIT, LIMIT) == [b"a" * LIMIT]
    assert _split(b"a" * LIMIT + b"\n", LIMIT) == [b"a" * LIMIT]


@pytest.mark.parametrize("step", [1, 7, LIMIT, 10 * LIMIT])
def test_skip_counts_the_lines_and_line_starts_that_push_yields(step: int) -> None:
    data = b"a" * LIMIT + b"\n\n" + b"b" * (2 * LIMIT + 5) + b"\nc\nx\ntail"
    pushed, skipped = console.LineSplitter(), console.LineSplitter()

    for i in range(0, len(data), step):
        pushed.push(data[i : i + step])
        skipped.skip(data[i : i + step])
        assert (skipped.n, skipped.line_start) == (pushed.n, pushed.line_start)

    assert (pushed.n, pushed.line_start) == (7, len(data) - len(b"tail"))
    pushed.finish()
    skipped.finish()
    assert (skipped.n, skipped.line_start) == (pushed.n, pushed.line_start)
    assert (pushed.n, pushed.line_start) == (8, len(data))


# --- block grammar -------------------------------------------------------

CONSOLE = """\
Building DAG of jobs...
rule solve:
    input: a.nc
    jobid: 3
    reason: Missing output files
Job 3: solving
Error in rule build:
    jobid: 4
    message: boom
plain
rule orphan:
    input: x
done here
Finished jobid: 3 (Rule: solve)
  indented but outside a block
"""

EXPECTED = [
    (1, "Building DAG of jobs...", None, False),
    (2, "rule solve:", 3, False),
    (3, "    input: a.nc", 3, False),
    (4, "    jobid: 3", 3, False),
    (5, "    reason: Missing output files", 3, False),
    (6, "Job 3: solving", 3, False),
    (7, "Error in rule build:", 4, True),
    (8, "    jobid: 4", 4, True),
    (9, "    message: boom", 4, True),
    (10, "plain", None, False),
    (11, "rule orphan:", None, False),
    (12, "    input: x", None, False),
    (13, "done here", None, False),
    (14, "Finished jobid: 3 (Rule: solve)", 3, False),
    (15, "  indented but outside a block", None, False),
]


def _tuples(lines: list[ConsoleLine]) -> list[tuple]:
    return [(line.n, line.text, line.job, line.error) for line in lines]


def test_line_tagger_tags_blocks_job_lines_and_untagged_lines() -> None:
    tagger = console.LineTagger()
    out = []
    for line in CONSOLE.splitlines():
        out += tagger.feed(line)
    out += tagger.flush()

    assert _tuples(out) == EXPECTED


def test_line_tagger_holds_block_lines_until_jobid_and_flushes_an_open_block() -> None:
    tagger = console.LineTagger()

    assert tagger.feed("rule a:") == []
    assert tagger.feed("    input: x") == []
    released = tagger.feed("    jobid: 9")
    assert [(x.n, x.job) for x in released] == [(1, 9), (2, 9), (3, 9)]
    assert [(x.n, x.job) for x in tagger.feed("    more")] == [(4, 9)]
    assert tagger.feed("localrule b:") == []
    assert [(x.n, x.job, x.error) for x in tagger.flush()] == [(5, None, False)]


def test_line_tagger_releases_an_open_block_of_1000_lines_untagged() -> None:
    tagger = console.LineTagger()
    held = []
    for text in ["rule a:", *["    x"] * 998]:
        held += tagger.feed(text)
    assert held == []

    released = tagger.feed("    x")

    assert [(x.n, x.job) for x in released] == [(n, None) for n in range(1, 1001)]
    assert [(x.n, x.job) for x in tagger.feed("    jobid: 3")] == [(1001, None)]
    assert tagger.flush() == []


def test_line_tagger_releases_a_block_holding_1_mib_of_text() -> None:
    tagger = console.LineTagger()
    long = " " * (64 * 1024)
    assert tagger.feed("rule a:") == []
    for _ in range(15):
        assert tagger.feed(long) == []

    assert [x.n for x in tagger.feed(long)] == list(range(1, 18))


def test_a_page_tags_a_block_with_a_line_over_64_kib(
    db: Session, make_run: Callable[..., Run]
) -> None:
    run = make_run(status=RunStatus.COMPLETED)
    files = "x" * (2 * LIMIT)
    console.append(
        run.id, f"Error in rule a:\n    input: {files}\n    jobid: 7\n    more\nplain\n"
    )

    assert [(x.n, x.job, x.error) for x in console.page(run.id)] == [
        *((n, 7, True) for n in range(1, 7)),
        (7, None, False),
    ]


def test_a_piece_of_a_broken_line_names_no_job_for_its_block() -> None:
    tagger = console.LineTagger()
    tagger.feed("rule a:")
    tagger.feed("    input: x")
    assert tagger.feed("  jobid: 99", continues=True) == []

    assert [x.job for x in tagger.feed("    jobid: 7")] == [7] * 4


@pytest.mark.parametrize(
    ("line", "jobs"),
    [
        pytest.param("Job 3: " + "x" * 2 * LIMIT, [3, 3, 3], id="tagged"),
        pytest.param("x" * LIMIT + "Job 7: y", [None, None], id="like-a-job-line"),
        pytest.param("x" * LIMIT + "rule a:", [None, None], id="like-a-block"),
    ],
)
def test_the_pieces_of_a_broken_line_outside_a_block_share_its_job(
    db: Session, make_run: Callable[..., Run], line: str, jobs: list[int | None]
) -> None:
    run = make_run(status=RunStatus.COMPLETED)
    console.append(run.id, f"{line}\n    jobid: 9\n")

    assert [x.job for x in console.page(run.id)] == [*jobs, None]


def test_a_page_tags_a_block_split_across_read_chunks(
    db: Session, make_run: Callable[..., Run]
) -> None:
    run = make_run(status=RunStatus.COMPLETED)
    body = "    input: " + "x" * 80 + "\n"
    count = _stream._CHUNK_SIZE // len(body) + 10  # the block spans two read chunks
    console.append(run.id, "rule a:\n" + body * count + "    jobid: 3\n")

    lines = console.page(run.id)

    assert len(lines) == count + 2
    assert {line.job for line in lines} == {3}
    assert [line.n for line in lines] == list(range(1, count + 3))


async def test_console_sse_frames_parse_to_the_same_objects(
    db: Session, make_run: Callable[..., Run]
) -> None:
    run = make_run(status=RunStatus.COMPLETED)
    console.append(run.id, CONSOLE)

    frames = [frame async for frame in console.console_sse(run.id)]

    assert frames[-1] == b"event: done\ndata: \n\n"
    parsed = [
        ConsoleLine.model_validate(json.loads(f.decode().removeprefix("data: ")))
        for f in frames[:-1]
    ]
    assert _tuples(parsed) == EXPECTED
    assert _tuples(console.page(run.id)) == EXPECTED


# --- pages and the job log -----------------------------------------------


def test_a_page_holds_the_lines_before_a_number_up_to_its_limit(
    db: Session, make_run: Callable[..., Run]
) -> None:
    run = make_run(status=RunStatus.COMPLETED)
    console.append(run.id, CONSOLE)

    assert _tuples(console.page(run.id, limit=4)) == EXPECTED[-4:]
    assert _tuples(console.page(run.id, before=7, limit=4)) == EXPECTED[2:6]
    assert _tuples(console.page(run.id, before=3)) == EXPECTED[:2]
    assert _tuples(console.page(run.id, before=99)) == EXPECTED
    assert console.page(run.id, before=1) == []
    assert console.page(make_run().id) == []


def test_pages_joined_equal_the_tagged_console(
    db: Session, make_run: Callable[..., Run]
) -> None:
    run = make_run(status=RunStatus.COMPLETED)
    block = "rule a:\n" + ("    p: " + "x" * 100 + "\n") * 300 + "    jobid: 5\n"
    text = (block + "plain\n" * 1000) * 3 + "unterminated"
    console.append(run.id, text)
    tagger = console.LineTagger()
    full = [line for part in text.split("\n") for line in tagger.feed(part)]
    full += tagger.flush()

    newer = console.page(run.id, limit=len(full) // 2)
    older = console.page(run.id, before=newer[0].n)

    assert older + newer == full
    assert console.page(run.id, before=1500, limit=700) == full[799:1499]


def test_a_page_past_4_mib_of_text_leaves_out_the_oldest_lines(
    db: Session, make_run: Callable[..., Run]
) -> None:
    run = make_run(status=RunStatus.COMPLETED)
    console.append(run.id, ("x" * (64 * 1024) + "\n") * 70)

    assert [line.n for line in console.page(run.id)] == list(range(7, 71))


def test_the_job_log_keeps_the_jobs_last_lines(
    db: Session, make_run: Callable[..., Run]
) -> None:
    run = make_run(status=RunStatus.COMPLETED)
    console.append(run.id, CONSOLE)

    assert console.job_log(run.id, 3, tail=2) == (
        "Job 3: solving\nFinished jobid: 3 (Rule: solve)"
    )
    assert console.job_log(run.id, 3, tail=0) == ""
    assert console.job_log(run.id, 99, tail=200) == ""
    assert console.job_log(make_run().id, 1, tail=200) == ""


def test_the_job_log_is_cut_to_its_last_64_kib(
    db: Session, make_run: Callable[..., Run]
) -> None:
    run = make_run(status=RunStatus.COMPLETED)
    console.append(run.id, "Job 1: " + "\u00e9" * (100 * 1024) + "\nJob 1: end\n")

    text = console.job_log(run.id, 1, tail=200)

    assert 64 * 1024 - 4 <= len(text.encode()) <= 64 * 1024
    # The line's last piece starts inside a character, and is the job's too.
    assert text.endswith("\ufffd" + "\u00e9" * 4099 + "\nJob 1: end")


def test_the_job_log_reads_only_the_last_8_mib(
    db: Session, make_run: Callable[..., Run]
) -> None:
    run = make_run(status=RunStatus.COMPLETED)
    filler = ("x" * 1023 + "\n") * (9 * 1024)
    console.append(run.id, "Job 1: old\n" + filler + "Job 2: new\n")

    assert console.job_log(run.id, 1, tail=200) == ""
    assert console.job_log(run.id, 2, tail=200) == "Job 2: new"


def test_first_append_sets_live(db: Session, make_run: Callable[..., Run]) -> None:
    run = make_run(status=RunStatus.RUNNING)
    assert console.state(run.id) is None

    console.append(run.id, "first\n")

    assert console.state(run.id) is RunLogState.LIVE


def test_an_append_after_the_monitors_time_is_dropped(
    db: Session, make_run: Callable[..., Run]
) -> None:
    for state in (RunLogState.ARCHIVING, RunLogState.PARTIAL):
        run = make_run(status=RunStatus.COMPLETED, state=state)

        assert console.append(run.id, "late\n") == 0, state

        assert console.state(run.id) is state
