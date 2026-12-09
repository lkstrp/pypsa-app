"""Where one path stands at the door."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class FileState:
    """Where one path stands after `materialize`.

    `present` is readable on the hub now, `live` names the run that blocks the door.
    """

    path: str
    state: Literal["present", "missing", "live"]
    size: int | None = None
    run_id: str | None = None
    # Set only by `peek`, for a `present` file.
    mtime_ns: int | None = None
