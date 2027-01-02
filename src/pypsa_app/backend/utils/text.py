"""Cut long text and long lists of names, and make file names encodable."""

import os
from collections.abc import Sequence


def cut(value: object, limit: int) -> str:
    """`value` as a string of at most `limit` characters, ending in "…" if cut."""
    text = str(value)
    if len(text) <= limit:
        return text
    return f"{text[: limit - 1]}…"


def cut_list(names: Sequence[object], cap: int, limit: int) -> str:
    """Return the first `cap` names, each cut to `limit`, and a count of the rest."""
    listed = ", ".join(cut(name, limit) for name in names[:cap])
    return f"{listed} +{len(names) - cap} more" if len(names) > cap else listed


def utf8_text(path: str) -> str:
    """Return a filesystem path with each byte that is not UTF-8 replaced."""
    return os.fsencode(path).decode(errors="replace")
