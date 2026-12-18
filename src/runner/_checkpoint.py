"""Named checkpoints: a test seam for races, inert in production."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

_armed: dict[str, Callable[[], None]] = {}


def checkpoint(name: str) -> None:
    """Call the callback a test armed for `name`, once. Does nothing otherwise."""
    fn = _armed.pop(name, None)
    if fn is not None:
        fn()


def arm(name: str, fn: Callable[[], None]) -> None:
    _armed[name] = fn


def disarm_all() -> list[str]:
    """Clear every callback and return the names that never fired."""
    names = list(_armed)
    _armed.clear()
    return names
