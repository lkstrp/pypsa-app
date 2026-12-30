"""The bodies of the shared store API."""

from __future__ import annotations

import pytest

from pypsa_app.backend.schemas.store import SnapshotEntry, SnapshotFile


@pytest.mark.parametrize(("mode", "kept"), [(0o4755, 0o755), (None, None)])
def test_snapshot_rows_carry_permission_bits_only(
    mode: int | None, kept: int | None
) -> None:
    file = SnapshotFile(path="f", hash="0" * 64, size=0, mode=mode)
    folder = SnapshotEntry(path="d", kind="dir", mode=mode)

    assert (file.mode, folder.mode) == (kept, kept)
