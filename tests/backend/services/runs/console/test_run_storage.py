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


def test_append_creates_the_run_dir_and_returns_the_size_so_far() -> None:
    run_id = _run_id()
    log = console.local_path(run_id)
    assert log.relative_to(settings_module.settings.runs_path).parts == (
        str(run_id),
        "stdout.log",
    )
    assert not log.parent.exists()
    assert console.size(run_id) == 0

    assert console.append(run_id, "hello\n") == 6
    assert console.append(run_id, "world\n") == 12

    assert console.size(run_id) == 12
    assert log.read_bytes() == b"hello\nworld\n"


def test_read_returns_the_slice_and_nothing_past_the_end() -> None:
    run_id = _run_id()
    assert console.read(run_id, offset=0, limit=10) == b""
    console.append(run_id, "0123456789")

    assert console.read(run_id, offset=2, limit=3) == b"234"
    assert console.read(run_id, offset=100, limit=10) == b""


def test_tail_starts_at_a_line_unless_the_whole_log_fits() -> None:
    run_id = _run_id()
    assert console.tail(run_id, max_bytes=100) == ""
    lines = [f"line-{i:02d}\n" for i in range(20)]
    console.append(run_id, "".join(lines))

    # The window lands in the middle of the fourth line from the end.
    assert console.tail(run_id, max_bytes=len(lines[0]) * 3 + 4) == "".join(lines[-3:])
    assert console.tail(run_id, max_bytes=4096) == "".join(lines)


def test_reset_keeps_the_directory_and_delete_removes_it() -> None:
    run_id = _run_id()
    log = console.local_path(run_id)
    console.append(run_id, "hello\n")

    # Twice each, an absent log is a no-op.
    for _ in range(2):
        console.reset(run_id)
        assert not log.exists()
        assert log.parent.is_dir()
    console.append(run_id, "hello\n")
    for _ in range(2):
        console.delete(run_id)
        assert not log.parent.exists()


def test_resume_is_the_recorded_backend_offset_else_the_size() -> None:
    run_id = _run_id()
    console.append(run_id, "0123456789")
    assert console.resume(run_id) == 10

    console.append(run_id, "�\n", cursor=12)
    assert (console.size(run_id), console.resume(run_id)) == (14, 12)

    console.reset(run_id)
    assert console.resume(run_id) == 0
