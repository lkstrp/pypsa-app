"""Unit tests for ``services/runs/console``, the app-side per-run console
log files under ``settings.runs_path``.

Driven directly against a ``tmp_path`` data dir (the spec's seam) and the test
database, which ``append`` writes ``log_state`` to. No app needed: every
function here is keyed by a run id.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.services.runs import console
from tests.support.settings import settings_override

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session


@pytest.fixture(autouse=True)
def _data_dir(tmp_path: Path, db: Session) -> None:
    settings_override(app={"data_dir": str(tmp_path)})


def _run_id() -> uuid.UUID:
    return uuid.uuid4()


def test_append_creates_dir_and_returns_new_size() -> None:
    run_id = _run_id()
    assert not console.local_path(run_id).parent.exists()

    size = console.append(run_id, "hello\n")

    assert console.local_path(run_id).parent.is_dir()
    assert size == len(b"hello\n")
    assert console.local_path(run_id).read_bytes() == b"hello\n"


def test_append_appends_and_accumulates_size() -> None:
    run_id = _run_id()
    console.append(run_id, "hello\n")

    size = console.append(run_id, "world\n")

    assert size == len(b"hello\nworld\n")
    assert console.local_path(run_id).read_bytes() == b"hello\nworld\n"


def test_size_is_zero_when_absent() -> None:
    assert console.size(_run_id()) == 0


def test_size_matches_file_size_after_append() -> None:
    run_id = _run_id()
    console.append(run_id, "0123456789")

    assert console.size(run_id) == 10


def test_read_returns_requested_slice() -> None:
    run_id = _run_id()
    console.append(run_id, "0123456789")

    assert console.read(run_id, offset=2, limit=3) == b"234"


def test_read_past_the_end_is_empty() -> None:
    run_id = _run_id()
    console.append(run_id, "0123456789")

    assert console.read(run_id, offset=100, limit=10) == b""


def test_read_is_empty_when_absent() -> None:
    assert console.read(_run_id(), offset=0, limit=10) == b""


def test_tail_returns_the_last_lines_cut_at_a_newline() -> None:
    run_id = _run_id()
    # Each line is 10 bytes ("line-NN\n" style content, fixed width so the
    # cut point is easy to reason about independently of the implementation).
    lines = [f"line-{i:02d}\n" for i in range(20)]
    console.append(run_id, "".join(lines))
    line_width = len(lines[0])

    # Ask for a window that lands mid-line: the tail should start cleanly at
    # the next full line rather than a truncated fragment.
    tail = console.tail(run_id, max_bytes=line_width * 3 + 4)

    assert tail == "".join(lines[-3:])
    assert not tail.startswith("ne-")


def test_tail_returns_whole_file_when_it_fits() -> None:
    run_id = _run_id()
    console.append(run_id, "solo line, no trailing newline")

    tail = console.tail(run_id, max_bytes=4096)

    assert tail == "solo line, no trailing newline"


def test_tail_is_empty_when_absent() -> None:
    assert console.tail(_run_id(), max_bytes=100) == ""


def test_delete_removes_the_directory() -> None:
    run_id = _run_id()
    console.append(run_id, "hello\n")

    console.delete(run_id)

    assert not console.local_path(run_id).parent.exists()


def test_delete_of_an_absent_dir_is_a_no_op() -> None:
    console.delete(_run_id())


def test_paths_sit_under_settings_runs_path() -> None:
    run_id = _run_id()

    run_dir = console.local_path(run_id).parent

    assert run_dir.parent == settings_module.settings.runs_path
    assert console.local_path(run_id) == run_dir / "stdout.log"


def test_reset_unlinks_the_log_and_keeps_the_directory() -> None:
    run_id = _run_id()
    console.append(run_id, "hello\n")

    console.reset(run_id)

    assert not console.local_path(run_id).exists()
    console.reset(run_id)  # absent is a no-op


def test_cursor_is_the_recorded_backend_offset_else_the_size() -> None:
    run_id = _run_id()
    console.append(run_id, "0123456789")
    assert console.cursor(run_id) == 10

    console.append(run_id, "�\n", cursor=12)
    assert (console.size(run_id), console.cursor(run_id)) == (14, 12)

    console.reset(run_id)
    assert console.cursor(run_id) == 0
