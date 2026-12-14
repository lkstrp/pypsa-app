"""Adopting a workdir file into the tier."""

from __future__ import annotations

import hashlib
import importlib
import os
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from pathlib import Path

mat = importlib.import_module("runner.plugin.pypsa_app_snapshot.materialise")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")
def test_adopt_of_an_unreadable_candidate_falls_back(tmp_path: Path) -> None:
    work, tier = tmp_path / "w", tmp_path / "t"
    work.mkdir()
    src = work / "net.nc"
    src.write_bytes(b"network bytes")
    src.chmod(0)
    assert mat._adopt_file(work, "net.nc", 13, sha(b"network bytes"), tier) is False
