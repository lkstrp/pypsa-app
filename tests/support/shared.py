"""Costly files that one xdist worker builds and every worker of the session reads.

The controller makes the folder, hands it to its workers and removes it at the end.
"""

from __future__ import annotations

import fcntl
import shutil
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

WORKERINPUT_KEY = "pypsa_app_shared_dir"

_root: Path | None = None


def start() -> None:
    """Make the session's folder, on the controller or without xdist."""
    install(tempfile.mkdtemp(prefix="pypsa-app-shared-"))


def install(root: str) -> None:
    """Take the folder the controller made."""
    global _root
    _root = Path(root)


def root() -> Path:
    """The session's folder."""
    assert _root is not None, "the root conftest has not started the session"
    return _root


def stop() -> None:
    """Remove the session's folder."""
    shutil.rmtree(root(), ignore_errors=True)


def built_once(name: str, build: Callable[[Path], None]) -> Path:
    """The folder `name`, filled by `build` in the first worker that asks for it.

    The other workers wait for it. Copy from it, never write to it.
    """
    done = root() / name
    with (root() / f"{name}.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not done.exists():
            partial = root() / f"{name}.partial"
            shutil.rmtree(partial, ignore_errors=True)
            partial.mkdir()
            build(partial)
            partial.rename(done)
    return done
