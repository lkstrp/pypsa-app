"""What callers of the bucket need without the S3 packages."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime


class BucketUnavailableError(Exception):
    """The bucket could not be reached or refused a call."""


@dataclass(frozen=True)
class ListedObject:
    """One bucket listing entry, ``last_modified`` timezone-aware."""

    key: str
    size: int
    last_modified: datetime


@dataclass(frozen=True)
class Part:
    hash: str
    size: int


@dataclass(frozen=True)
class ChunkList:
    """The parts of a blob stored above the part size, in order."""

    size: int
    part_size: int
    parts: tuple[Part, ...]
