"""Cuts for long text and long lists in the assistant's tool results."""

from collections.abc import Sequence
from dataclasses import dataclass

from pypsa_app.backend.utils.text import cut

__all__ = ["Capped", "capped", "cut"]


@dataclass(frozen=True)
class Capped[T]:
    """The first rows of a list, with its full length and what to say about it."""

    total: int
    rows: list[T]
    note: str

    @property
    def hidden(self) -> int:
        """How many items `rows` leaves out."""
        return self.total - len(self.rows)


def capped[T](items: Sequence[T], cap: int, *, noun: str, hint: str = "") -> Capped[T]:
    """Keep the first `cap` items, with an empty note when none are left out."""
    total = len(items)
    note = ""
    if total > cap:
        note = f"Showing the first {cap} of {total} {noun}."
        if hint:
            note = f"{note} {hint}"
    return Capped(total=total, rows=list(items[:cap]), note=note)
