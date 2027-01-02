"""An adoption candidate swapped for a FIFO must not block the restore."""

from __future__ import annotations

import importlib
import io
import os
import threading
from typing import TYPE_CHECKING

from runner.plugin.pypsa_app_snapshot import FileRow
from tests.support.fifo import call_without_blocking

if TYPE_CHECKING:
    from pathlib import Path

mat = importlib.import_module("runner.plugin.pypsa_app_snapshot._materialise")


def test_copy_source_does_not_block_on_a_fifo(tmp_path: Path) -> None:
    fifo = tmp_path / "net.nc"
    os.mkfifo(fifo)  # a writer swapped the regular file after lstat
    result: list[object] = []
    t = threading.Thread(
        target=lambda: result.append(mat._copy_source(fifo, io.BytesIO())),
        daemon=True,
    )
    t.start()
    t.join(2)
    blocked = t.is_alive()
    if blocked:  # release the reader so the thread ends
        os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
        t.join(2)
    assert not blocked, "open() of the FIFO blocked the adoption"
    assert result == [None]


def test_holds_row_does_not_block_on_a_fifo(tmp_path: Path) -> None:
    fifo = tmp_path / "net.nc"
    fifo.write_bytes(b"x")
    st = fifo.lstat()
    fifo.unlink()
    os.mkfifo(fifo)
    row = FileRow(path="net.nc", hash="0" * 64, size=1, mtime_ns=None, mode=None)

    assert not call_without_blocking(
        fifo, lambda: mat._holds_row(tmp_path, st, row, tmp_path / "tier")
    )
