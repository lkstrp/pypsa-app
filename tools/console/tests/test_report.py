"""Tests for the batch manifest."""

from __future__ import annotations

from typing import TYPE_CHECKING

from console.evals.report import BatchManifest, now, write_manifest

if TYPE_CHECKING:
    from pathlib import Path


def test_manifest_round_trips(tmp_path: Path) -> None:
    manifest = BatchManifest(
        batch="b",
        started_at=now(),
        kinds=["concept"],
    )
    write_manifest(tmp_path, manifest)
    loaded = BatchManifest.model_validate_json((tmp_path / "manifest.json").read_text())
    assert loaded == manifest
