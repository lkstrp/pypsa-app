"""The packaged persona pool, read once: parsing its YAML outweighs most tests."""

from __future__ import annotations

from functools import cache
from typing import TYPE_CHECKING

from console.evals.personas import load_personas

if TYPE_CHECKING:
    from console.evals.personas import Persona


@cache
def packaged() -> list[Persona]:
    """The shared pool, to read and never to change."""
    return load_personas()
