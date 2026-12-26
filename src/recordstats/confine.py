"""Which files an untrusted record may read, its own and those in a link root.

This module must not load the engine, as the roots are set at startup.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from recordstats.errors import CorruptRecordError

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

_FILE_NAME = re.compile(r"[A-Za-z0-9_]+")

_link_roots: tuple[Callable[[], Path], ...] = ()


def set_record_link_roots(*roots: Callable[[], Path]) -> None:
    """Set the directories a record's links may lead into, for this process.

    Each is asked for on every open, as it may change. Without any, a link must stay
    inside its record.
    """
    global _link_roots  # noqa: PLW0603  # process-wide by design, like the cache
    _link_roots = roots


def allowed_target(link: Path, record_dir: Path) -> tuple[Path, Path]:
    """Return where `link` of the resolved `record_dir` leads, and the root it is in.

    It may lead into the record or a link root, else it is refused. A dangling link
    into a root is fine, as a store may fill its files on demand.
    """
    target = link.resolve()
    for root in (record_dir, *(root().resolve() for root in _link_roots)):
        if target.is_relative_to(root):
            return target, root
    msg = "the stored record is malformed: a link leads out of it"
    raise CorruptRecordError(msg)


def require_plain_file_names(files: dict[str, Any]) -> None:
    """Refuse a manifest whose `files` name a parquet file by more than its name.

    datarecord joins each name to the record's path without a check.
    """
    for kind in ("dimensions", "attributes"):
        names = files.get(kind)
        # datarecord refuses anything but a list.
        for name in names if isinstance(names, list) else ():
            if not isinstance(name, str) or not _FILE_NAME.fullmatch(name):
                msg = "the stored record is malformed: its manifest has a bad file name"
                raise CorruptRecordError(msg)
