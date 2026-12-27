"""A project folder swapped for a host link in the middle of a scan."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pathlib import Path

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
