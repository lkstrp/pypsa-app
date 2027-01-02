"""Helpers for the cluster-side site tier."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

from runner.plugin.pypsa_app_snapshot._walk import tier_object

if TYPE_CHECKING:
    from pathlib import Path


def stock(tier: Path, data: bytes) -> Path:
    """Put `data` into the tier under its hash, returns the blob's path."""
    blob = tier_object(tier, hashlib.sha256(data).hexdigest())
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(data)
    return blob
