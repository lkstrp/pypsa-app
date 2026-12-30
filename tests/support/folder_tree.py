"""What a folder holds, to assert that nothing in it changed."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path


def folder_tree(folder: Path) -> dict[str, bytes | None]:
    """Return every path below `folder` with its bytes, None for a directory."""
    return {
        str(p.relative_to(folder)): p.read_bytes() if p.is_file() else None
        for p in folder.rglob("*")
    }
