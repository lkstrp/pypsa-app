"""Arm named checkpoints for one test and fail it if one is never hit."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

from runner import _checkpoint

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator


@contextmanager
def checkpoints() -> Iterator[Callable[[str, Callable[[], None]], None]]:
    failed = True
    try:
        yield _checkpoint.arm
        failed = False
    finally:
        unfired = _checkpoint.disarm_all()
    if not failed and unfired:
        raise AssertionError(f"checkpoints never hit: {unfired}")
