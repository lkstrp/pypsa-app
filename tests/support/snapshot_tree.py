"""A workdir tree with every kind of link and folder the snapshot walk meets."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path


def link_tree(root: Path, tmp_path: Path, *, file_mtime_ns: int | None = None) -> None:
    """Build files, folders, in-tree links, an escaping link, a dangling link and a
    FIFO under `root`, with the escape target in `tmp_path`."""
    file = root / "results/2026-12-01/a.csv"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(b"a")
    if file_mtime_ns is not None:
        os.utime(file, ns=(file_mtime_ns, file_mtime_ns))
    (root / "results/plots").mkdir()
    (root / "latest").symlink_to("results/2026-12-01")
    (root / "abs").symlink_to(root.resolve() / "results/2026-12-01/a.csv")
    outside = tmp_path / "outside.txt"
    outside.write_text("x")
    (root / "out").symlink_to(outside)
    (root / "dangling").symlink_to("nowhere")
    os.mkfifo(root / "pipe")
