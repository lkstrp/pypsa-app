"""What a chart definition binds to: the annotation-only types chart modules share.

A leaf: it imports nothing from the app, so any chart module can import it plainly.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from pypsa_app.backend.services.store.digest import Stamp

__all__ = ["Binds", "Bound", "combine"]

Binds = Literal["records", "files"]


@dataclass(frozen=True)
class Bound:
    """A definition's inputs: ordered paths of one project, their version and locals.

    `read` maps each file `bind` hashed by reading to its stamp and hash.
    """

    project_id: str
    binds: Binds
    paths: tuple[str, ...]
    version: str
    locals: Mapping[str, Path] = field(default_factory=dict)
    read: Mapping[str, tuple[Stamp, str]] = field(default_factory=dict)


def combine(paths: Sequence[str], versions: Sequence[str]) -> str:
    """Return the one version of `paths`, from the version of each."""
    pairs = [[p, v] for p, v in zip(paths, versions, strict=True)]
    return hashlib.sha256(json.dumps(pairs).encode()).hexdigest()
