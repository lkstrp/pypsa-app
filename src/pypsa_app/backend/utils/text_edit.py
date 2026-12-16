"""Single-occurrence text replacement shared by the assistant's edit tools."""

from dataclasses import dataclass


@dataclass(frozen=True)
class NotFound:
    """``old`` does not occur in the text."""


@dataclass(frozen=True)
class Ambiguous:
    """``old`` occurs more than once; ``count`` is at least 2."""

    count: int


def replace_once(text: str, old: str, new: str) -> str | NotFound | Ambiguous:
    """Replace ``old`` if no second match starts after the first, overlapping or not."""
    i = text.find(old)
    if i == -1:
        return NotFound()
    if text.find(old, i + 1) != -1:
        return Ambiguous(max(text.count(old), 2))
    return text[:i] + new + text[i + len(old) :]
