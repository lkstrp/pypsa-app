"""A project folder or file swapped for a host link in the middle of a read."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import pytest


def swap_while_hashing(
    monkeypatch: pytest.MonkeyPatch, folder: Path, outside: Path
) -> None:
    """Move `folder` away and link its path to `outside` at the first hash taken."""
    real = hashlib.sha256

    def swap_then_hash(*args: Any, **kwargs: Any) -> Any:
        if not folder.is_symlink():
            folder.rename(folder.parent.parent / "aside")
            folder.symlink_to(outside)
        return real(*args, **kwargs)

    monkeypatch.setattr(hashlib, "sha256", swap_then_hash)


def swap_on_open(monkeypatch: pytest.MonkeyPatch, file: Path, outside: Path) -> None:
    """Replace `file` with a link to `outside` just before it is first opened.

    A folder is moved next to `outside` instead of removed.
    """
    real_os, real_path = os.open, Path.open

    def swap(opened: Any) -> None:
        if Path(opened).name == file.name and not file.is_symlink():
            if file.is_dir():
                file.rename(outside.parent / f"aside-{file.name}")
            else:
                file.unlink()
            file.symlink_to(outside)

    def os_open(path: Any, *args: Any, **kwargs: Any) -> int:
        swap(path)
        return real_os(path, *args, **kwargs)

    def path_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        swap(self)
        return real_path(self, *args, **kwargs)

    monkeypatch.setattr(os, "open", os_open)
    monkeypatch.setattr(Path, "open", path_open)
