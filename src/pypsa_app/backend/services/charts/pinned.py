"""Drawing over exactly the inputs a bound version names.

A guest can replace a file at any time, so a payload is cached only when the bytes
it was drawn from are the ones in its key.
"""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import replace
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from pypsa_app.backend.services.charts.bound import combine
from pypsa_app.backend.services.charts.inputs.kinds import NETCDF, RASTER
from pypsa_app.backend.workdir.networks import record_version
from pypsa_app.backend.workdir.verified import hashed_copy
from recordstats import CorruptRecordError

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from pypsa_app.backend.services.charts.bound import Bound

__all__ = ["draw_pinned"]

# The large inputs, whose copy is left for the next chart of the same file.
_KEPT = NETCDF | RASTER


def draw_pinned[P](bound: Bound, draw: Callable[[Bound], P]) -> tuple[P, bool]:
    """Draw over `bound` and tell whether `bound.version` names what was drawn.

    Files are drawn from hashed private copies, as a stamp checked after the draw
    misses a directory swapped in and back.
    """
    if bound.binds == "records":
        payload = draw(bound)
        return payload, _records_version(bound) == bound.version
    copies: dict[str, Path] = {}
    digests: list[str] = []
    with ExitStack() as held:
        for path in bound.paths:
            keep = PurePosixPath(path).suffix.lower() in _KEPT
            copy = hashed_copy(bound.locals[path], path, keep=keep)
            copies[path], digest = held.enter_context(copy)
            digests.append(digest)
        payload = draw(replace(bound, locals=copies))
    return payload, combine(bound.paths, digests) == bound.version


def _records_version(bound: Bound) -> str | None:
    try:
        versions = [record_version(bound.locals[path]) for path in bound.paths]
    except (CorruptRecordError, OSError):
        return None
    return combine(bound.paths, versions)
