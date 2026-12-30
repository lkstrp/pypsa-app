"""Fake how much room the disk has."""

import shutil
from types import SimpleNamespace

import pytest


def patch_free_space(monkeypatch: pytest.MonkeyPatch, free: int) -> None:
    """Make `shutil.disk_usage` report `free` bytes for any path."""
    monkeypatch.setattr(shutil, "disk_usage", lambda _path: SimpleNamespace(free=free))
