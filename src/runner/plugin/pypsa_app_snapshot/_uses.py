"""Last-use records of a tier's objects, read by the site sweep.

`<tier>/uses/<digest[:2]>/<digest>` is an empty file whose mtime is the object's last
use. An object's own mtime is stamped for Snakemake and must not move, so use goes
in a sidecar. Touched at most once an hour.
"""

from __future__ import annotations

import os
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

USES_DIR = "uses"
TOUCH_INTERVAL_S = 3600


def use_record(tier: Path, digest: str) -> Path:
    return tier / USES_DIR / digest[:2] / digest


def touch_use(tier: Path, digest: str, now: float | None = None) -> None:
    """Record a use of `digest` in `tier`, a no-op within the hour of the last one.

    A record ahead of `now` is rewritten.

    Never raises: a read-only or full tier must not fail the caller's real work.
    """
    now = time.time() if now is None else now
    record = use_record(tier, digest)
    try:
        if 0 <= now - record.stat().st_mtime < TOUCH_INTERVAL_S:
            return
    except FileNotFoundError:
        pass
    except OSError:
        return
    try:
        record.parent.mkdir(parents=True, exist_ok=True)
        record.touch(exist_ok=True)
        os.utime(record, (now, now))
    except OSError:
        return
