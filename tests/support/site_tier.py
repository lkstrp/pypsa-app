"""Helpers for the cluster-side site tier."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

from runner.plugin.pypsa_app_snapshot.walk import tier_object

if TYPE_CHECKING:
    from pathlib import Path


def stock(tier: Path, data: bytes, *, read_only: bool = False) -> str:
    """Put `data` into the tier under its hash and return the hash."""
    digest = hashlib.sha256(data).hexdigest()
    blob = tier_object(tier, digest)
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(data)
    if read_only:
        blob.chmod(0o444)
    return digest
