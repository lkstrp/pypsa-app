"""An adoption candidate swapped for a FIFO must not block the restore."""

from __future__ import annotations

import importlib
import io
import os
import threading
from typing import TYPE_CHECKING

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
