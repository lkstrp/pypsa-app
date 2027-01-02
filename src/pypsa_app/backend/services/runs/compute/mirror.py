"""`Mirror` is how a backend's workdir reaches the hub after a run.

`HubMirror` is the identity: a local run executes on the hub's own filesystem,
so there is nothing to pull and every path already lies under the hub workdir.
A backend that executes elsewhere brings its own mirror.
"""

from __future__ import annotations

import asyncio
import os
import posixpath
from pathlib import Path

from pypsa_app.backend.services.runs.compute import (
    DeliveryAnswer,
    contained_path,
    require_valid_workdir,
)
from pypsa_app.backend.workdir.verified import FileChangedError, open_verified

__all__ = ["HubMirror"]


def _read_tail(workdir: str, path: str, limit: int) -> str | None:
    # A linked log folder is fine as long as it stays inside the workdir.
    resolved = Path(path).resolve()
    if not resolved.is_relative_to(Path(workdir).resolve()):
        return None
    try:
        with open_verified(resolved) as handle:
            size = handle.seek(0, os.SEEK_END)
            handle.seek(max(0, size - limit))
            raw = handle.read(limit)
    except (FileNotFoundError, FileChangedError):
        return None
    return raw.decode("utf-8", errors="replace")


class HubMirror:
    """The execution root is the hub workdir itself."""

    async def deliver_results(
        self,
        job_id: str,  # noqa: ARG002 matches Mirror interface
        workdir: str,  # noqa: ARG002 matches Mirror interface
    ) -> DeliveryAnswer:
        """Return 'none', since a hub run has no cluster to propose from."""
        return "none"

    @property
    def shares_storage(self) -> bool:
        return True

    async def workdir_relative(self, workdir: str, path: str) -> str | None:
        require_valid_workdir(workdir)
        resolved = contained_path(workdir, path)
        if resolved is None:
            return None
        return posixpath.relpath(resolved, posixpath.normpath(workdir))

    async def read_workdir_tail(
        self, workdir: str, path: str, limit: int
    ) -> str | None:
        require_valid_workdir(workdir)
        resolved = contained_path(workdir, path)
        if resolved is None:
            return None
        return await asyncio.to_thread(_read_tail, workdir, resolved, limit)
