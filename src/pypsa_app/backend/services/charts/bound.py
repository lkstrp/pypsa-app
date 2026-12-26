"""What a chart definition binds to: the annotation-only types chart modules share.

A leaf: it imports nothing from the app, so any chart module can import it plainly.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from pypsa_app.backend.services.store.digest import Stamp

__all__ = ["Binds", "Bound"]

Binds = Literal["records", "files"]


@dataclass(frozen=True)
class Bound:
    """A definition's inputs: ordered paths, their version and local copies.

    `read` maps each file `bind` hashed by reading to its stamp and hash.
    """

    binds: Binds
    paths: tuple[str, ...]
    version: str
    locals: Mapping[str, Path] = field(default_factory=dict)
    read: Mapping[str, tuple[Stamp, str]] = field(default_factory=dict)
